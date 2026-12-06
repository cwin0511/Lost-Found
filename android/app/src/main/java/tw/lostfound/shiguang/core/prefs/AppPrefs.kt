package tw.lostfound.shiguang.core.prefs

import android.content.Context
import androidx.datastore.core.DataStore
import androidx.datastore.preferences.core.Preferences
import androidx.datastore.preferences.core.booleanPreferencesKey
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import dagger.hilt.android.qualifiers.ApplicationContext
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.map
import tw.lostfound.shiguang.BuildConfig
import javax.inject.Inject
import javax.inject.Singleton

private val Context.dataStore: DataStore<Preferences> by preferencesDataStore(name = "shiguang_prefs")

data class ServerConfig(
    val lanUrl: String = "",
    val wanUrl: String = "",
    val certSha256: String = "",
) {
    val isPaired: Boolean
        get() = (lanUrl.isNotBlank() || wanUrl.isNotBlank()) && certSha256.isNotBlank()
}

data class SessionState(
    val accessToken: String = "",
    val refreshToken: String = "",
    val username: String = "",
    val role: String = "",
    val displayName: String = "",
) {
    val isLoggedIn: Boolean get() = accessToken.isNotBlank() && refreshToken.isNotBlank()
    val isAdmin: Boolean get() = role == "admin"
}

@Singleton
class AppPrefs @Inject constructor(
    @ApplicationContext private val context: Context,
) {
    private object Keys {
        val LAN_URL = stringPreferencesKey("lan_url")
        val WAN_URL = stringPreferencesKey("wan_url")
        val CERT_SHA256 = stringPreferencesKey("cert_sha256")
        val APPLIED_BUILD_CERT_SHA = stringPreferencesKey("applied_build_cert_sha")
        val ACCESS_TOKEN = stringPreferencesKey("access_token")
        val REFRESH_TOKEN = stringPreferencesKey("refresh_token")
        val USERNAME = stringPreferencesKey("username")
        val ROLE = stringPreferencesKey("role")
        val DISPLAY_NAME = stringPreferencesKey("display_name")
        val REALTIME_NOTIFY = booleanPreferencesKey("realtime_notify")
        val COLOROS_GUIDE_SHOWN = booleanPreferencesKey("coloros_guide_shown")
    }

    private fun resolveConfig(p: Preferences): ServerConfig {
        val defaultSha = BuildConfig.DEFAULT_CERT_SHA256
        val defaultLan = BuildConfig.DEFAULT_LAN_URL
        val defaultWan = BuildConfig.DEFAULT_WAN_URL
        val storedLan = p[Keys.LAN_URL].orEmpty()
        val storedWan = p[Keys.WAN_URL].orEmpty()
        val storedSha = p[Keys.CERT_SHA256].orEmpty()
        val buildFingerprint = "$defaultSha|$defaultWan"
        val buildNotYetApplied = defaultSha.isNotBlank() && p[Keys.APPLIED_BUILD_CERT_SHA] != buildFingerprint
        val targetsDefaultServer = storedLan.isBlank() || storedLan == defaultLan
        return if (buildNotYetApplied && targetsDefaultServer) {
            ServerConfig(
                lanUrl = defaultLan,
                wanUrl = defaultWan,
                certSha256 = defaultSha,
            )
        } else {
            ServerConfig(
                lanUrl = storedLan.ifBlank { defaultLan },
                wanUrl = storedWan.ifBlank { if (targetsDefaultServer) defaultWan else "" },
                certSha256 = storedSha.ifBlank { defaultSha },
            )
        }
    }

    val serverConfig: Flow<ServerConfig> = context.dataStore.data.map(::resolveConfig)

    val sessionState: Flow<SessionState> = context.dataStore.data.map { p ->
        SessionState(
            accessToken = p[Keys.ACCESS_TOKEN] ?: "",
            refreshToken = p[Keys.REFRESH_TOKEN] ?: "",
            username = p[Keys.USERNAME] ?: "",
            role = p[Keys.ROLE] ?: "",
            displayName = p[Keys.DISPLAY_NAME] ?: "",
        )
    }

    val realtimeNotifyEnabled: Flow<Boolean> = context.dataStore.data.map { p ->
        p[Keys.REALTIME_NOTIFY] ?: true
    }

    val colorOsGuideShown: Flow<Boolean> = context.dataStore.data.map { p ->
        p[Keys.COLOROS_GUIDE_SHOWN] ?: false
    }

    suspend fun getServerConfigOnce(): ServerConfig {
        syncBuildDefaultsIfUpdated()
        return serverConfig.first()
    }

    suspend fun syncBuildDefaultsIfUpdated() {
        val defaultSha = BuildConfig.DEFAULT_CERT_SHA256
        if (defaultSha.isBlank()) return
        val buildFingerprint = "$defaultSha|${BuildConfig.DEFAULT_WAN_URL}"
        context.dataStore.edit { p ->
            if (p[Keys.APPLIED_BUILD_CERT_SHA] == buildFingerprint) return@edit
            val storedLan = p[Keys.LAN_URL].orEmpty()
            if (storedLan.isBlank() || storedLan == BuildConfig.DEFAULT_LAN_URL) {
                p[Keys.LAN_URL] = BuildConfig.DEFAULT_LAN_URL
                p[Keys.WAN_URL] = BuildConfig.DEFAULT_WAN_URL
                p[Keys.CERT_SHA256] = defaultSha
            }
            p[Keys.APPLIED_BUILD_CERT_SHA] = buildFingerprint
        }
    }

    suspend fun getSessionOnce(): SessionState = sessionState.first()

    suspend fun saveServerConfig(lan: String, wan: String, sha256: String) {
        context.dataStore.edit { p ->
            p[Keys.LAN_URL] = lan.trim().trimEnd('/')
            p[Keys.WAN_URL] = wan.trim().trimEnd('/')
            p[Keys.CERT_SHA256] = sha256.lowercase().replace(":", "").trim()
            if (BuildConfig.DEFAULT_CERT_SHA256.isNotBlank()) {
                p[Keys.APPLIED_BUILD_CERT_SHA] = "${BuildConfig.DEFAULT_CERT_SHA256}|${BuildConfig.DEFAULT_WAN_URL}"
            }
        }
    }

    suspend fun saveSession(
        accessToken: String,
        refreshToken: String,
        username: String? = null,
        role: String? = null,
        displayName: String? = null,
    ) {
        context.dataStore.edit { p ->
            p[Keys.ACCESS_TOKEN] = accessToken
            p[Keys.REFRESH_TOKEN] = refreshToken
            if (username != null) p[Keys.USERNAME] = username
            if (role != null) p[Keys.ROLE] = role
            if (displayName != null) p[Keys.DISPLAY_NAME] = displayName
        }
    }

    suspend fun clearSession() {
        context.dataStore.edit { p ->
            p.remove(Keys.ACCESS_TOKEN)
            p.remove(Keys.REFRESH_TOKEN)
            p.remove(Keys.USERNAME)
            p.remove(Keys.ROLE)
            p.remove(Keys.DISPLAY_NAME)
        }
    }

    suspend fun setRealtimeNotifyEnabled(enabled: Boolean) {
        context.dataStore.edit { it[Keys.REALTIME_NOTIFY] = enabled }
    }

    suspend fun markColorOsGuideShown() {
        context.dataStore.edit { it[Keys.COLOROS_GUIDE_SHOWN] = true }
    }
}
