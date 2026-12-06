package tw.lostfound.shiguang.core.network

import android.content.Context
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.runBlocking
import okhttp3.HttpUrl
import okhttp3.HttpUrl.Companion.toHttpUrlOrNull
import okhttp3.Interceptor
import okhttp3.Request
import okhttp3.Response
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.prefs.ServerConfig
import java.io.IOException
import java.util.concurrent.TimeUnit
import javax.inject.Inject
import javax.inject.Singleton

const val PLACEHOLDER_BASE_URL = "https://shiguang.local:8443/"

@Singleton
class EndpointSelector @Inject constructor(
    @ApplicationContext private val context: Context,
    private val prefs: AppPrefs,
) {
    @Volatile
    private var cachedConfig: ServerConfig = ServerConfig()

    @Volatile
    private var wanStickyUntilMs: Long = 0L

    fun updateCache(cfg: ServerConfig) {
        cachedConfig = cfg
        wanStickyUntilMs = 0L
    }

    fun getConfig(): ServerConfig {
        if (!cachedConfig.isPaired) {
            cachedConfig = runBlocking { prefs.getServerConfigOnce() }
        }
        return cachedConfig
    }

    fun allowedHosts(): Set<String> {
        val cfg = getConfig()
        return buildSet {
            cfg.lanUrl.toHttpUrlOrNull()?.host?.lowercase()?.let(::add)
            cfg.wanUrl.toHttpUrlOrNull()?.host?.lowercase()?.let(::add)
        }
    }

    private fun isCellularOnly(): Boolean = runCatching {
        val cm = context.getSystemService(Context.CONNECTIVITY_SERVICE) as? ConnectivityManager ?: return false
        val caps = cm.getNetworkCapabilities(cm.activeNetwork ?: return false) ?: return false
        caps.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) &&
            !caps.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) &&
            !caps.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET)
    }.getOrDefault(false)

    fun preferredBaseUrls(nowMs: Long = System.currentTimeMillis()): List<HttpUrl> {
        val cfg = getConfig()
        val lan = cfg.lanUrl.toHttpUrlOrNull()
        val wan = cfg.wanUrl.toHttpUrlOrNull()
        // On 4G/5G without Wi-Fi, skip private LAN IP immediately (0ms delay)
        if (wan != null && isCellularOnly()) {
            return listOf(wan)
        }
        val preferWan = nowMs < wanStickyUntilMs && wan != null
        return buildList {
            if (preferWan) {
                wan?.let(::add)
                lan?.let(::add)
            } else {
                lan?.let(::add)
                wan?.let(::add)
            }
        }
    }

    fun markLanFailed(nowMs: Long = System.currentTimeMillis()) {
        wanStickyUntilMs = nowMs + 10 * 60 * 1000L
    }

    fun markLanSucceeded() {
        wanStickyUntilMs = 0L
    }

    fun activeBaseUrl(): String {
        return preferredBaseUrls().firstOrNull()?.toString()?.trimEnd('/') ?: ""
    }
}

class FailoverInterceptor(
    private val selector: EndpointSelector,
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val orig = chain.request()
        val targets = selector.preferredBaseUrls()
        if (targets.isEmpty()) {
            throw IOException("尚未配對伺服器，請先掃描管理後台的配對 QR Code")
        }

        val isLanPrimary = targets[0] == selector.getConfig().lanUrl.toHttpUrlOrNull()

        val primary = rewriteUrl(orig, targets[0])
        val lanChain = if (targets.size > 1 && isLanPrimary) {
            chain.withConnectTimeout(1200, TimeUnit.MILLISECONDS)
        } else {
            chain
        }

        return try {
            val resp = lanChain.proceed(primary)
            if (targets[0] == selector.getConfig().lanUrl.toHttpUrlOrNull()) {
                selector.markLanSucceeded()
            }
            resp
        } catch (firstErr: IOException) {
            if (targets.size < 2) throw firstErr
            if (targets[0] == selector.getConfig().lanUrl.toHttpUrlOrNull()) {
                selector.markLanFailed()
            }
            val fallbackReq = rewriteUrl(orig, targets[1])
            chain.proceed(fallbackReq)
        }
    }

    private fun rewriteUrl(req: Request, base: HttpUrl): Request {
        val newUrl = req.url.newBuilder()
            .scheme(base.scheme)
            .host(base.host)
            .port(base.port)
            .build()
        return req.newBuilder().url(newUrl).build()
    }
}
