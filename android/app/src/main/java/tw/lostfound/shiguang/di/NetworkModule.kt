package tw.lostfound.shiguang.di

import android.content.Context
import android.os.Build
import coil.ImageLoader
import coil.decode.GifDecoder
import coil.decode.ImageDecoderDecoder
import coil.disk.DiskCache
import coil.memory.MemoryCache
import dagger.Module
import dagger.Provides
import dagger.hilt.InstallIn
import dagger.hilt.android.qualifiers.ApplicationContext
import dagger.hilt.components.SingletonComponent
import kotlinx.serialization.json.Json
import okhttp3.Cache
import okhttp3.ConnectionPool
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import java.io.File
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.AuthHeaderInterceptor
import tw.lostfound.shiguang.core.network.EndpointSelector
import tw.lostfound.shiguang.core.network.FailoverInterceptor
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.PinnedHostnameVerifier
import tw.lostfound.shiguang.core.network.PinnedTrustManager
import tw.lostfound.shiguang.core.network.TokenRefreshAuthenticator
import tw.lostfound.shiguang.core.network.buildPinnedSslSocketFactory
import tw.lostfound.shiguang.core.prefs.AppPrefs
import java.util.concurrent.TimeUnit
import javax.inject.Named
import javax.inject.Singleton

@Module
@InstallIn(SingletonComponent::class)
object NetworkModule {

    @Provides
    @Singleton
    fun provideJson(): Json = Json {
        ignoreUnknownKeys = true
        encodeDefaults = true
        isLenient = true
    }

    @Provides
    @Singleton
    fun providePinnedTrustManager(selector: EndpointSelector): PinnedTrustManager {
        return PinnedTrustManager { selector.getConfig().certSha256 }
    }

    @Provides
    @Singleton
    fun provideHostnameVerifier(selector: EndpointSelector): PinnedHostnameVerifier {
        return PinnedHostnameVerifier { selector.allowedHosts() }
    }

    @Provides
    @Singleton
    @Named("base")
    fun provideBasePinnedOkHttp(
        @ApplicationContext context: Context,
        selector: EndpointSelector,
        trustManager: PinnedTrustManager,
        hostnameVerifier: PinnedHostnameVerifier,
    ): OkHttpClient {
        val ssl = buildPinnedSslSocketFactory(trustManager)
        return OkHttpClient.Builder()
            .sslSocketFactory(ssl.socketFactory, trustManager)
            .hostnameVerifier(hostnameVerifier)
            .connectionPool(ConnectionPool(8, 5, TimeUnit.MINUTES))
            .cache(Cache(File(context.cacheDir, "http_cache"), 25L * 1024 * 1024))
            .addInterceptor(FailoverInterceptor(selector))
            .connectTimeout(10, TimeUnit.SECONDS)
            .readTimeout(60, TimeUnit.SECONDS)
            .writeTimeout(60, TimeUnit.SECONDS)
            .build()
    }

    @Provides
    @Singleton
    fun provideOkHttpClient(
        prefs: AppPrefs,
        @Named("base") baseClient: OkHttpClient,
        json: Json,
    ): OkHttpClient {
        return baseClient.newBuilder()
            .addInterceptor(AuthHeaderInterceptor(prefs))
            .authenticator(TokenRefreshAuthenticator(prefs, { baseClient }, json))
            .build()
    }

    @Provides
    @Singleton
    fun provideRetrofit(okHttp: OkHttpClient, json: Json): Retrofit {
        return Retrofit.Builder()
            .baseUrl(PLACEHOLDER_BASE_URL)
            .client(okHttp)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
    }

    @Provides
    @Singleton
    fun provideApiService(retrofit: Retrofit): ApiService = retrofit.create(ApiService::class.java)

    @Provides
    @Singleton
    fun provideImageLoader(
        @ApplicationContext context: Context,
        okHttp: OkHttpClient,
    ): ImageLoader {
        return ImageLoader.Builder(context)
            .okHttpClient(okHttp)
            .memoryCache {
                MemoryCache.Builder(context)
                    .maxSizePercent(0.25)
                    .build()
            }
            .diskCache {
                DiskCache.Builder()
                    .directory(File(context.cacheDir, "image_cache"))
                    .maxSizeBytes(120L * 1024 * 1024)
                    .build()
            }
            .respectCacheHeaders(true)
            .components {
                if (Build.VERSION.SDK_INT >= 28) {
                    add(ImageDecoderDecoder.Factory())
                } else {
                    add(GifDecoder.Factory())
                }
            }
            .crossfade(160)
            .build()
    }
}
