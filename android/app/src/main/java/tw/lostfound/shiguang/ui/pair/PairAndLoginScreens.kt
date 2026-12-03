package tw.lostfound.shiguang.ui.pair

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material.icons.filled.Security
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import com.journeyapps.barcodescanner.ScanContract
import com.journeyapps.barcodescanner.ScanOptions
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.EndpointSelector
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.LoginRequest
import tw.lostfound.shiguang.core.network.parsePairQr
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.prefs.ServerConfig
import tw.lostfound.shiguang.service.PushNotifyService
import javax.inject.Inject

@HiltViewModel
class AuthPairViewModel @Inject constructor(
    private val prefs: AppPrefs,
    private val selector: EndpointSelector,
    private val okHttp: OkHttpClient,
    private val api: ApiService,
) : ViewModel() {

    private val _busy = MutableStateFlow(false)
    val busy = _busy.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    val serverConfig = prefs.serverConfig
    val sessionState = prefs.sessionState

    fun clearError() {
        _error.value = null
    }

    fun applyQrAndVerify(rawQr: String, onPaired: () -> Unit) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            try {
                val payload = parsePairQr(rawQr)
                saveAndTest(payload.lan, payload.wan, payload.sha256, onPaired)
            } catch (e: Exception) {
                _error.value = e.message ?: "QR Code 格式不正確"
            } finally {
                _busy.value = false
            }
        }
    }

    fun saveAndTest(lan: String, wan: String, sha256: String, onPaired: () -> Unit) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            try {
                val cleanSha = sha256.lowercase().replace(":", "").trim()
                require(cleanSha.length == 64) { "SHA-256 指紋必須為 64 碼十六進位字元" }
                require(lan.startsWith("https://") || wan.startsWith("https://")) {
                    "請至少輸入一個 https:// 伺服器位址"
                }
                val cfg = ServerConfig(lan.trim().trimEnd('/'), wan.trim().trimEnd('/'), cleanSha)
                selector.updateCache(cfg)
                prefs.saveServerConfig(cfg.lanUrl, cfg.wanUrl, cfg.certSha256)

                val ok = withContext(Dispatchers.IO) {
                    val req = Request.Builder().url("${PLACEHOLDER_BASE_URL}api/health").build()
                    okHttp.newCall(req).execute().use { it.isSuccessful }
                }
                if (!ok) throw IllegalStateException("伺服器健康檢查未回應 200 OK")
                onPaired()
            } catch (e: Exception) {
                _error.value = "連線或憑證釘選失敗：${e.message}"
            } finally {
                _busy.value = false
            }
        }
    }

    fun login(username: String, password: String, context: android.content.Context, onLoggedIn: () -> Unit) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            try {
                val res = api.login(LoginRequest(username.trim(), password))
                prefs.saveSession(
                    accessToken = res.access_token,
                    refreshToken = res.refresh_token,
                    username = username.trim(),
                    role = res.role,
                    displayName = res.display_name,
                )
                PushNotifyService.start(context)
                onLoggedIn()
            } catch (e: Exception) {
                _error.value = if (e.message?.contains("429") == true) {
                    "連續登入錯誤過多，帳號與 IP 已暫時鎖定 15 分鐘"
                } else {
                    "登入失敗：請檢查帳號密碼或網路連線（${e.message}）"
                }
            } finally {
                _busy.value = false
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun PairScreen(
    onPaired: () -> Unit,
    vm: AuthPairViewModel = hiltViewModel(),
) {
    val cfg by vm.serverConfig.collectAsState(initial = ServerConfig())
    val busy by vm.busy.collectAsState()
    val error by vm.error.collectAsState()

    var lan by remember(cfg.lanUrl) { mutableStateOf(cfg.lanUrl) }
    var wan by remember(cfg.wanUrl) { mutableStateOf(cfg.wanUrl) }
    var sha by remember(cfg.certSha256) { mutableStateOf(cfg.certSha256) }

    val qrLauncher = rememberLauncherForActivityResult(ScanContract()) { result ->
        val contents = result.contents ?: return@rememberLauncherForActivityResult
        vm.applyQrAndVerify(contents, onPaired)
    }

    Scaffold(
        topBar = { TopAppBar(title = { Text("伺服器安全配對") }) },
    ) { pad ->
        Column(
            modifier = Modifier
                .padding(pad)
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                Column(modifier = Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        Icon(Icons.Default.Security, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                        Text("HTTPS ＋ SHA-256 憑證釘選", style = MaterialTheme.typography.titleMedium)
                    }
                    Text(
                        "請開啟管理後台的 /pair 頁面並掃描 QR Code，App 會自動儲存內網與外網（No-IP）位址並綁定憑證指紋。",
                        style = MaterialTheme.typography.bodyMedium,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                    )
                    Button(
                        onClick = {
                            val opts = ScanOptions().apply {
                                setPrompt("對準後台 /pair 配對 QR Code")
                                setBeepEnabled(false)
                                setOrientationLocked(true)
                            }
                            qrLauncher.launch(opts)
                        },
                        enabled = !busy,
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Icon(Icons.Default.QrCodeScanner, contentDescription = null)
                        Spacer(Modifier.width(8.dp))
                        Text("掃描配對 QR Code")
                    }
                }
            }

            if (error != null) {
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                    Text(
                        error.orEmpty(),
                        modifier = Modifier.padding(12.dp),
                        color = MaterialTheme.colorScheme.onErrorContainer,
                    )
                }
            }

            Text("或手動輸入伺服器資訊", style = MaterialTheme.typography.titleMedium)
            OutlinedTextField(
                value = lan,
                onValueChange = { lan = it },
                label = { Text("內網 HTTPS URL（例：https://192.168.1.50:8443）") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = wan,
                onValueChange = { wan = it },
                label = { Text("外網 / No-IP URL（選填）") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = sha,
                onValueChange = { sha = it },
                label = { Text("憑證 SHA-256 指紋（64 碼十六進位）") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedButton(
                onClick = { vm.saveAndTest(lan, wan, sha, onPaired) },
                enabled = !busy,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (busy) CircularProgressIndicator(modifier = Modifier.size(18.dp), strokeWidth = 2.dp)
                else Text("驗證連線並儲存配對")
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LoginScreen(
    onLoggedIn: () -> Unit,
    onRepair: () -> Unit,
    vm: AuthPairViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val busy by vm.busy.collectAsState()
    val error by vm.error.collectAsState()
    val cfg by vm.serverConfig.collectAsState(initial = ServerConfig())

    var username by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("登入拾光系統") },
                actions = {
                    TextButton(onClick = onRepair) { Text("重新配對") }
                },
            )
        },
    ) { pad ->
        Column(
            modifier = Modifier
                .padding(pad)
                .fillMaxSize()
                .padding(24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text("拾光 Lost&Found", style = MaterialTheme.typography.headlineLarge, color = MaterialTheme.colorScheme.primary)
            Text(
                "已連線伺服器：${cfg.lanUrl.ifBlank { cfg.wanUrl }}",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            if (error != null) {
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                    Text(error.orEmpty(), modifier = Modifier.padding(12.dp), color = MaterialTheme.colorScheme.onErrorContainer)
                }
            }

            OutlinedTextField(
                value = username,
                onValueChange = { username = it; vm.clearError() },
                label = { Text("帳號（admin 或 owner）") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = password,
                onValueChange = { password = it; vm.clearError() },
                label = { Text("密碼") },
                visualTransformation = PasswordVisualTransformation(),
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            Button(
                onClick = { vm.login(username, password, ctx, onLoggedIn) },
                enabled = !busy && username.isNotBlank() && password.isNotBlank(),
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) {
                if (busy) CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp, color = MaterialTheme.colorScheme.onPrimary)
                else Text("登入", fontWeight = FontWeight.Bold)
            }
        }
    }
}
