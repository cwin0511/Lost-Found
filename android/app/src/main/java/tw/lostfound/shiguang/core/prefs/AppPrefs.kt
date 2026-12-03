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
        val ACCESS_TOKEN = stringPreferencesKey("access_token")
        val REFRESH_TOKEN = stringPreferencesKey("refresh_token")
        val USERNAME = stringPreferencesKey("username")
        val ROLE = stringPreferencesKey("role")
        val DISPLAY_NAME = stringPreferencesKey("display_name")
        val REALTIME_NOTIFY = booleanPreferencesKey("realtime_notify")
        val COLOROS_GUIDE_SHOWN = booleanPreferencesKey("coloros_guide_shown")
    }

    val serverConfig: Flow<ServerConfig> = context.dataStore.data.map { p ->
        ServerConfig(
            lanUrl = p[Keys.LAN_URL] ?: "",
            wanUrl = p[Keys.WAN_URL] ?: "",
            certSha256 = p[Keys.CERT_SHA256] ?: "",
        )
    }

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

    suspend fun getServerConfigOnce(): ServerConfig = serverConfig.first()

    suspend fun getSessionOnce(): SessionState = sessionState.first()

    suspend fun saveServerConfig(lan: String, wan: String, sha256: String) {
        context.dataStore.edit { p ->
            p[Keys.LAN_URL] = lan.trim().trimEnd('/')
            p[Keys.WAN_URL] = wan.trim().trimEnd('/')
            p[Keys.CERT_SHA256] = sha256.lowercase().replace(":", "").trim()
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
