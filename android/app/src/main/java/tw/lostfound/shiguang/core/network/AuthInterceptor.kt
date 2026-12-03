package tw.lostfound.shiguang.core.network

import kotlinx.coroutines.runBlocking
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import okhttp3.Authenticator
import okhttp3.Interceptor
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import okhttp3.Route
import tw.lostfound.shiguang.core.network.dto.RefreshRequest
import tw.lostfound.shiguang.core.network.dto.TokenResponse
import tw.lostfound.shiguang.core.prefs.AppPrefs

class AuthHeaderInterceptor(
    private val prefs: AppPrefs,
) : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val req = chain.request()
        val path = req.url.encodedPath
        if (path.endsWith("/api/auth/login") || path.endsWith("/api/auth/refresh")) {
            return chain.proceed(req)
        }
        val token = runBlocking { prefs.getSessionOnce().accessToken }
        if (token.isBlank()) return chain.proceed(req)
        return chain.proceed(
            req.newBuilder()
                .header("Authorization", "Bearer $token")
                .build()
        )
    }
}

class TokenRefreshAuthenticator(
    private val prefs: AppPrefs,
    private val refreshClientProvider: () -> OkHttpClient,
    private val json: Json,
) : Authenticator {
    private val lock = Any()

    override fun authenticate(route: Route?, response: Response): Request? {
        if (responseCount(response) >= 2) return null
        val path = response.request.url.encodedPath
        if (path.endsWith("/api/auth/login") || path.endsWith("/api/auth/refresh")) return null

        synchronized(lock) {
            val current = runBlocking { prefs.getSessionOnce() }
            val sentAuth = response.request.header("Authorization")?.removePrefix("Bearer ")?.trim()
            if (current.accessToken.isNotBlank() && sentAuth != current.accessToken) {
                return response.request.newBuilder()
                    .header("Authorization", "Bearer ${current.accessToken}")
                    .build()
            }
            if (current.refreshToken.isBlank()) return null

            val bodyJson = json.encodeToString(RefreshRequest(current.refreshToken))
            val req = Request.Builder()
                .url("${PLACEHOLDER_BASE_URL}api/auth/refresh")
                .post(bodyJson.toRequestBody("application/json".toMediaType()))
                .build()

            return try {
                refreshClientProvider().newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) {
                        runBlocking { prefs.clearSession() }
                        return null
                    }
                    val parsed = json.decodeFromString<TokenResponse>(resp.body?.string().orEmpty())
                    runBlocking {
                        prefs.saveSession(
                            accessToken = parsed.access_token,
                            refreshToken = parsed.refresh_token,
                            role = parsed.role,
                            displayName = parsed.display_name,
                        )
                    }
                    response.request.newBuilder()
                        .header("Authorization", "Bearer ${parsed.access_token}")
                        .build()
                }
            } catch (_: Exception) {
                null
            }
        }
    }

    private fun responseCount(response: Response): Int {
        var r: Response? = response
        var count = 1
        while (r?.priorResponse != null) {
            count++
            r = r.priorResponse
        }
        return count
    }
}
