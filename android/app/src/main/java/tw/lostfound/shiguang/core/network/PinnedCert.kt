package tw.lostfound.shiguang.core.network

import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.security.KeyStore
import java.security.MessageDigest
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import javax.net.ssl.HostnameVerifier
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLSession
import javax.net.ssl.TrustManager
import javax.net.ssl.TrustManagerFactory
import javax.net.ssl.X509TrustManager

@Serializable
data class PairPayload(
    val lan: String = "",
    val wan: String = "",
    val sha256: String = "",
)

fun parsePairQr(raw: String): PairPayload {
    val json = Json { ignoreUnknownKeys = true }
    val p = json.decodeFromString<PairPayload>(raw.trim())
    val normSha = p.sha256.lowercase().replace(":", "").trim()
    require(normSha.length == 64 && normSha.all { it in '0'..'9' || it in 'a'..'f' }) {
        "無效的憑證 SHA-256 指紋"
    }
    require(p.lan.startsWith("https://") || p.wan.startsWith("https://")) {
        "QR 內容必須包含 HTTPS 伺服器位址"
    }
    return p.copy(
        lan = p.lan.trim().trimEnd('/'),
        wan = p.wan.trim().trimEnd('/'),
        sha256 = normSha,
    )
}

fun certSha256Hex(cert: X509Certificate): String {
    val digest = MessageDigest.getInstance("SHA-256").digest(cert.encoded)
    return digest.joinToString("") { "%02x".format(it) }
}

class PinnedTrustManager(
    private val expectedShaProvider: () -> String,
) : X509TrustManager {
    private val systemTrustManager: X509TrustManager? = runCatching {
        val tmf = TrustManagerFactory.getInstance(TrustManagerFactory.getDefaultAlgorithm())
        tmf.init(null as KeyStore?)
        tmf.trustManagers.filterIsInstance<X509TrustManager>().firstOrNull()
    }.getOrNull()

    override fun checkClientTrusted(chain: Array<out X509Certificate>?, authType: String?) = Unit

    override fun checkServerTrusted(chain: Array<out X509Certificate>?, authType: String?) {
        val leaf = chain?.firstOrNull()
            ?: throw CertificateException("伺服器未提供憑證")
        val expected = expectedShaProvider().lowercase().replace(":", "").trim()
        val actual = certSha256Hex(leaf)
        if (expected.length == 64 && MessageDigest.isEqual(actual.toByteArray(), expected.toByteArray())) {
            return
        }
        // Allow public CA certificates (e.g. Cloudflare Tunnel) when system CA chain validates cleanly;
        // PinnedHostnameVerifier still restricts connections strictly to the configured LAN/WAN hosts.
        val sys = systemTrustManager
        if (sys != null) {
            try {
                sys.checkServerTrusted(chain, authType)
                return
            } catch (_: CertificateException) {
                // Fall through to report pin mismatch for self-signed/untrusted certs
            }
        }
        if (expected.length != 64) {
            throw CertificateException("尚未設定伺服器憑證指紋，請先掃描配對 QR Code")
        }
        throw CertificateException("伺服器憑證指紋不符（預期 $expected，實際 $actual）")
    }

    override fun getAcceptedIssuers(): Array<X509Certificate> =
        systemTrustManager?.acceptedIssuers ?: emptyArray()
}

class PinnedHostnameVerifier(
    private val allowedHostProvider: () -> Set<String>,
) : HostnameVerifier {
    override fun verify(hostname: String?, session: SSLSession?): Boolean {
        val peerCert = session?.peerCertificates?.firstOrNull() as? X509Certificate ?: return false
        val allowed = allowedHostProvider()
        val host = hostname?.lowercase()?.trim().orEmpty()
        return host in allowed && certSha256Hex(peerCert).isNotEmpty()
    }
}

fun buildPinnedSslSocketFactory(trustManager: PinnedTrustManager): SSLContext {
    return SSLContext.getInstance("TLS").apply {
        init(null, arrayOf<TrustManager>(trustManager), null)
    }
}
