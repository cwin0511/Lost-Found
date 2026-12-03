package tw.lostfound.shiguang.ui.claim

import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.BatteryAlert
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Logout
import androidx.compose.material.icons.filled.NotificationsActive
import androidx.compose.material.icons.filled.QrCodeScanner
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import tw.lostfound.shiguang.core.common.ColorOsHelper
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.EndpointSelector
import tw.lostfound.shiguang.core.network.dto.*
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.prefs.ServerConfig
import tw.lostfound.shiguang.core.prefs.SessionState
import tw.lostfound.shiguang.service.PushNotifyService
import javax.inject.Inject

@HiltViewModel
class MiscViewModel @Inject constructor(
    private val api: ApiService,
    private val prefs: AppPrefs,
    private val selector: EndpointSelector,
) : ViewModel() {

    val sessionState = prefs.sessionState
    val serverConfig = prefs.serverConfig
    val realtimeNotify = prefs.realtimeNotifyEnabled

    private val _notifications = MutableStateFlow<List<NotificationDto>>(emptyList())
    val notifications = _notifications.asStateFlow()

    private val _busy = MutableStateFlow(false)
    val busy = _busy.asStateFlow()

    private val _message = MutableStateFlow<String?>(null)
    val message = _message.asStateFlow()

    private val _matchedIds = MutableStateFlow<List<String>>(emptyList())
    val matchedIds = _matchedIds.asStateFlow()

    fun loadNotifications() {
        viewModelScope.launch {
            runCatching { api.listNotifications() }.onSuccess { _notifications.value = it.notifications }
        }
    }

    fun markRead(id: Int) {
        viewModelScope.launch {
            runCatching { api.markNotificationRead(id) }
            loadNotifications()
        }
    }

    fun submitClaim(itemId: String, feature: String, lostPlace: String, secretNote: String, onDone: () -> Unit) {
        viewModelScope.launch {
            _busy.value = true
            _message.value = null
            runCatching {
                api.submitClaim(
                    ClaimCreateDto(
                        item_id = itemId,
                        answers = mapOf(
                            "外觀或獨有特徵" to feature,
                            "可能遺失時間與地點" to lostPlace,
                            "內容物或內部細節" to secretNote,
                        ),
                    )
                )
            }
                .onSuccess {
                    _message.value = "認領申請已送出！管理員審核後將透過推播通知您。"
                    onDone()
                }
                .onFailure { _message.value = "送出失敗：${it.message}" }
            _busy.value = false
        }
    }

    fun submitLostReport(desc: String, category: String?, imageBytes: ByteArray?) {
        viewModelScope.launch {
            _busy.value = true
            _message.value = null
            runCatching {
                if (imageBytes != null) {
                    val part = MultipartBody.Part.createFormData(
                        "file",
                        "lost.jpg",
                        imageBytes.toRequestBody("image/jpeg".toMediaType()),
                    )
                    api.createLostReportMultipart(
                        description = desc.toRequestBody("text/plain".toMediaType()),
                        category = category?.toRequestBody("text/plain".toMediaType()),
                        file = part,
                    )
                } else {
                    api.createLostReport(LostReportCreateJson(description = desc, category = category))
                }
            }.onSuccess { res ->
                _matchedIds.value = res.matched_item_ids
                _message.value = if (res.matched_item_ids.isNotEmpty()) {
                    "登記成功！並立即比對到 ${res.matched_item_ids.size} 件疑似相符物品"
                } else {
                    "遺失登記已建立！新失物入庫時將自動比對並推播通知您。"
                }
            }.onFailure {
                _message.value = "登記失敗：${it.message}"
            }
            _busy.value = false
        }
    }

    fun setRealtimeNotify(context: android.content.Context, enabled: Boolean) {
        viewModelScope.launch {
            prefs.setRealtimeNotifyEnabled(enabled)
            if (enabled) PushNotifyService.start(context) else PushNotifyService.stop(context)
        }
    }

    fun activeUrl(): String = selector.activeBaseUrl()

    fun logout(context: android.content.Context, onLoggedOut: () -> Unit) {
        viewModelScope.launch {
            val rf = prefs.getSessionOnce().refreshToken
            runCatching { if (rf.isNotBlank()) api.logout(RefreshRequest(rf)) }
            PushNotifyService.stop(context)
            prefs.clearSession()
            onLoggedOut()
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ClaimScreen(
    itemId: String,
    onBack: () -> Unit,
    vm: MiscViewModel = hiltViewModel(),
) {
    val busy by vm.busy.collectAsState()
    val msg by vm.message.collectAsState()
    var feature by remember { mutableStateOf("") }
    var lostPlace by remember { mutableStateOf("") }
    var secretNote by remember { mutableStateOf("") }
    var submitted by remember { mutableStateOf(false) }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("申請認領驗證") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, null) } },
            )
        },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Text("為防止冒領，請盡可能描述只有失主才知道的細節，管理員將比對隱藏原始照片與櫃台證件。", style = MaterialTheme.typography.bodyMedium)
            OutlinedTextField(feature, { feature = it }, label = { Text("外觀品牌、刮痕或配件特徵") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(lostPlace, { lostPlace = it }, label = { Text("遺失時間與大約地點") }, modifier = Modifier.fillMaxWidth())
            OutlinedTextField(secretNote, { secretNote = it }, label = { Text("內容物或內部隱藏細節") }, minLines = 2, modifier = Modifier.fillMaxWidth())
            if (msg != null) {
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) {
                    Row(Modifier.padding(12.dp), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        Icon(Icons.Default.CheckCircle, null)
                        Text(msg.orEmpty())
                    }
                }
            }
            Button(
                onClick = { vm.submitClaim(itemId, feature, lostPlace, secretNote) { submitted = true } },
                enabled = !busy && !submitted && feature.isNotBlank(),
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) {
                Text(if (submitted) "已送出申請" else "提交認領申請")
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun LostReportScreen(
    onBack: () -> Unit,
    onOpenItem: (String) -> Unit,
    vm: MiscViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val busy by vm.busy.collectAsState()
    val msg by vm.message.collectAsState()
    val matched by vm.matchedIds.collectAsState()

    var desc by remember { mutableStateOf("") }
    var imageBytes by remember { mutableStateOf<ByteArray?>(null) }
    val picker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri != null) {
            imageBytes = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("遺失登記與自動推播") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, null) } },
            )
        },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            OutlinedTextField(
                value = desc,
                onValueChange = { desc = it },
                label = { Text("詳細描述遺失物品（例：黑色 PORTER 短夾、約 12/2 遺失於圖書館）") },
                minLines = 3,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedButton(onClick = { picker.launch("image/*") }, modifier = Modifier.fillMaxWidth()) {
                Text(if (imageBytes != null) "已附加參考照片（點擊更換）" else "附加類似參考照片（選填）")
            }
            Button(
                onClick = { vm.submitLostReport(desc, null, imageBytes) },
                enabled = !busy && desc.isNotBlank(),
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) { Text("送出登記並立即比對") }

            if (msg != null) {
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer)) {
                    Text(msg.orEmpty(), modifier = Modifier.padding(14.dp))
                }
            }
            matched.forEach { iid ->
                ElevatedCard(modifier = Modifier.fillMaxWidth().clickable { onOpenItem(iid) }) {
                    Text("點擊查看比對物品 3D 模型：$iid", modifier = Modifier.padding(14.dp), fontWeight = FontWeight.Medium)
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun NotificationsScreen(
    onBack: () -> Unit,
    onOpenItem: (String) -> Unit,
    vm: MiscViewModel = hiltViewModel(),
) {
    val list by vm.notifications.collectAsState()
    LaunchedEffect(Unit) { vm.loadNotifications() }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("通知中心") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, null) } },
            )
        },
    ) { pad ->
        LazyColumn(modifier = Modifier.padding(pad).fillMaxSize().padding(14.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            items(list, key = { it.id }) { n ->
                ElevatedCard(
                    modifier = Modifier.fillMaxWidth().clickable {
                        vm.markRead(n.id)
                        val iid = n.payload["item_id"]?.toString()?.trim('"')
                        if (!iid.isNullOrBlank()) onOpenItem(iid)
                    },
                    colors = CardDefaults.elevatedCardColors(
                        containerColor = if (n.read) MaterialTheme.colorScheme.surface else MaterialTheme.colorScheme.primaryContainer.copy(alpha = 0.45f)
                    ),
                ) {
                    Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Icon(Icons.Default.NotificationsActive, null, tint = MaterialTheme.colorScheme.primary)
                            Text(n.title, fontWeight = FontWeight.Bold)
                        }
                        Text(n.body, style = MaterialTheme.typography.bodyMedium)
                        Text(n.created_at.take(16).replace("T", " "), style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onBack: () -> Unit,
    onRepair: () -> Unit,
    onLoggedOut: () -> Unit,
    vm: MiscViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val session by vm.sessionState.collectAsState(initial = SessionState())
    val cfg by vm.serverConfig.collectAsState(initial = ServerConfig())
    val rt by vm.realtimeNotify.collectAsState(initial = true)

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("系統設定與連線") },
                navigationIcon = { IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, null) } },
            )
        },
    ) { pad ->
        Column(modifier = Modifier.padding(pad).fillMaxSize().padding(18.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
            ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                    Text("目前帳號：${session.displayName}（${session.role}）", fontWeight = FontWeight.Bold)
                    Text("內網位址：${cfg.lanUrl}")
                    Text("外網位址：${cfg.wanUrl.ifBlank { "未設定" }}")
                    Text("目前活躍通道：${vm.activeUrl()}")
                }
            }

            Row(modifier = Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.SpaceBetween) {
                Text("背景 WebSocket 即時推播（免 FCM）")
                Switch(checked = rt, onCheckedChange = { vm.setRealtimeNotify(ctx, it) })
            }

            OutlinedButton(onClick = { ColorOsHelper.openBatteryOptimizationSettings(ctx) }, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Default.BatteryAlert, null)
                Spacer(Modifier.width(8.dp))
                Text("OnePlus / ColorOS 背景省電白名單設定")
            }

            OutlinedButton(onClick = onRepair, modifier = Modifier.fillMaxWidth()) {
                Icon(Icons.Default.QrCodeScanner, null)
                Spacer(Modifier.width(8.dp))
                Text("重新掃描配對 QR Code")
            }

            Button(
                onClick = { vm.logout(ctx, onLoggedOut) },
                colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.Default.Logout, null)
                Spacer(Modifier.width(8.dp))
                Text("登出")
            }
        }
    }
}
