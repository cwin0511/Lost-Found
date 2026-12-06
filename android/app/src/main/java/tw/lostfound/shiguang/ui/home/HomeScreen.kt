package tw.lostfound.shiguang.ui.home

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.ExperimentalSharedTransitionApi
import androidx.compose.animation.SharedTransitionScope
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.spring
import androidx.compose.animation.core.tween
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.CameraAlt
import androidx.compose.material.icons.filled.FactCheck
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.PostAdd
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Settings
import androidx.compose.material.icons.filled.SystemUpdate
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import tw.lostfound.shiguang.BuildConfig
import tw.lostfound.shiguang.core.common.ColorOsHelper
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.AppLatestDto
import tw.lostfound.shiguang.core.network.dto.ItemDto
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.prefs.SessionState
import java.io.File
import javax.inject.Inject

@HiltViewModel
class HomeViewModel @Inject constructor(
    private val api: ApiService,
    private val prefs: AppPrefs,
    private val okHttp: OkHttpClient,
) : ViewModel() {

    val sessionState = prefs.sessionState
    val colorOsShown = prefs.colorOsGuideShown

    private val _recentItems = MutableStateFlow<List<ItemDto>>(emptyList())
    val recentItems = _recentItems.asStateFlow()

    private val _retakeItems = MutableStateFlow<List<ItemDto>>(emptyList())
    val retakeItems = _retakeItems.asStateFlow()

    private val _pendingClaims = MutableStateFlow(0)
    val pendingClaims = _pendingClaims.asStateFlow()

    private val _unreadNotifs = MutableStateFlow(0)
    val unreadNotifs = _unreadNotifs.asStateFlow()

    private val _latestApk = MutableStateFlow<AppLatestDto?>(null)
    val latestApk = _latestApk.asStateFlow()

    private val _downloadingApk = MutableStateFlow(false)
    val downloadingApk = _downloadingApk.asStateFlow()

    fun refresh() {
        viewModelScope.launch {
            runCatching { api.listItems(status = "available", limit = 10) }
                .onSuccess { _recentItems.value = it.items }
            if (prefs.getSessionOnce().isAdmin) {
                runCatching { api.listItems(status = "needs_retake", limit = 10) }
                    .onSuccess { _retakeItems.value = it.items }
                runCatching { api.listClaims() }
                    .onSuccess { _pendingClaims.value = it.claims.count { c -> c.status == "pending" } }
            }
            runCatching { api.listNotifications() }
                .onSuccess { _unreadNotifs.value = it.unread_count }
            runCatching { api.getLatestApp() }
                .onSuccess {
                    if (it.has_apk && it.version_code > BuildConfig.VERSION_CODE) {
                        _latestApk.value = it
                    }
                }
        }
    }

    fun dismissColorOsGuide() {
        viewModelScope.launch { prefs.markColorOsGuideShown() }
    }

    fun downloadAndInstallApk(context: android.content.Context) {
        val info = _latestApk.value ?: return
        viewModelScope.launch {
            _downloadingApk.value = true
            runCatching {
                val apkFile = withContext(Dispatchers.IO) {
                    val dir = File(context.cacheDir, "updates").apply { mkdirs() }
                    val dst = File(dir, "lostfound-update.apk")
                    val path = info.download_path.trimStart('/')
                    val req = Request.Builder().url("${PLACEHOLDER_BASE_URL}$path").build()
                    okHttp.newCall(req).execute().use { resp ->
                        if (!resp.isSuccessful) error("下載失敗：${resp.code}")
                        resp.body!!.byteStream().use { input ->
                            dst.outputStream().use { out -> input.copyTo(out) }
                        }
                    }
                    dst
                }
                ColorOsHelper.installApk(context, apkFile)
            }
            _downloadingApk.value = false
        }
    }
}

@OptIn(ExperimentalSharedTransitionApi::class)
@Composable
fun AnimatedSplashScreen(
    sharedScope: SharedTransitionScope,
    animatedScope: androidx.compose.animation.AnimatedVisibilityScope,
    onDone: () -> Unit,
) {
    val sweep = remember { Animatable(0f) }
    LaunchedEffect(Unit) {
        sweep.animateTo(1f, animationSpec = tween(750, easing = FastOutSlowInEasing))
        delay(350)
        onDone()
    }

    Box(
        modifier = Modifier
            .fillMaxSize()
            .background(
                Brush.verticalGradient(
                    listOf(Color(0xFF0F766E), Color(0xFF115E59), Color(0xFF0B3B38))
                )
            ),
        contentAlignment = Alignment.Center,
    ) {
        Column(horizontalAlignment = Alignment.CenterHorizontally, verticalArrangement = Arrangement.spacedBy(18.dp)) {
            with(sharedScope) {
                Box(
                    modifier = Modifier
                        .size(116.dp)
                        .sharedElement(
                            state = rememberSharedContentState("app_logo"),
                            animatedVisibilityScope = animatedScope,
                        ),
                    contentAlignment = Alignment.Center,
                ) {
                    Canvas(modifier = Modifier.fillMaxSize()) {
                        val p = sweep.value
                        drawCircle(
                            color = Color(0xFFCCFBF1).copy(alpha = 0.25f),
                            style = Stroke(width = 8f),
                        )
                        drawArc(
                            color = Color(0xFFF59E0B),
                            startAngle = -90f,
                            sweepAngle = 360f * p,
                            useCenter = false,
                            style = Stroke(width = 10f, cap = StrokeCap.Round),
                        )
                        drawCircle(
                            color = Color.White,
                            radius = size.minDimension * 0.17f * (0.4f + 0.6f * p),
                            center = Offset(size.width / 2f, size.height / 2f),
                        )
                    }
                }
                Text(
                    "拾光 Lost&Found",
                    style = MaterialTheme.typography.headlineLarge,
                    color = Color.White,
                    modifier = Modifier.sharedElement(
                        state = rememberSharedContentState("app_title"),
                        animatedVisibilityScope = animatedScope,
                    ),
                )
            }
            Text(
                "物品照片建檔與智慧招領",
                style = MaterialTheme.typography.bodyLarge,
                color = Color(0xFFCCFBF1),
            )
        }
    }
}

@OptIn(ExperimentalSharedTransitionApi::class, ExperimentalMaterial3Api::class)
@Composable
fun HomeScreen(
    sharedScope: SharedTransitionScope,
    animatedScope: androidx.compose.animation.AnimatedVisibilityScope,
    onStartScan: () -> Unit,
    onOpenSearch: () -> Unit,
    onOpenLostReport: () -> Unit,
    onOpenNotifications: () -> Unit,
    onOpenSettings: () -> Unit,
    onOpenItemDetail: (String) -> Unit,
    onOpenRetakeItem: (String) -> Unit,
    onOpenClaimReview: () -> Unit = {},
    vm: HomeViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val session by vm.sessionState.collectAsState(initial = SessionState())
    val recent by vm.recentItems.collectAsState()
    val retakes by vm.retakeItems.collectAsState()
    val pendingClaims by vm.pendingClaims.collectAsState()
    val unread by vm.unreadNotifs.collectAsState()
    val latestApk by vm.latestApk.collectAsState()
    val downloadingApk by vm.downloadingApk.collectAsState()
    val colorOsShown by vm.colorOsShown.collectAsState(initial = true)

    LaunchedEffect(Unit) { vm.refresh() }

    // Staggered spring entrance for the 2 hero feature cards
    val card1Anim = remember { Animatable(0f) }
    val card2Anim = remember { Animatable(0f) }
    LaunchedEffect(Unit) {
        card1Anim.animateTo(1f, spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessLow))
        delay(80)
        card2Anim.animateTo(1f, spring(dampingRatio = Spring.DampingRatioMediumBouncy, stiffness = Spring.StiffnessLow))
    }

    if (!colorOsShown && ColorOsHelper.isBatteryOptimized(ctx)) {
        AlertDialog(
            onDismissRequest = { vm.dismissColorOsGuide() },
            title = { Text("保持即時比對推播不中斷") },
            text = {
                Text("系統背景可能會休眠未加入白名單的連線。建議允許本 App「忽略電池最佳化 / 允許背景執行」，以便即時收到失物配對通知。")
            },
            confirmButton = {
                Button(onClick = {
                    vm.dismissColorOsGuide()
                    ColorOsHelper.openBatteryOptimizationSettings(ctx)
                }) { Text("前往設定") }
            },
            dismissButton = {
                TextButton(onClick = { vm.dismissColorOsGuide() }) { Text("稍後再說") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                        with(sharedScope) {
                            Box(
                                modifier = Modifier
                                    .size(30.dp)
                                    .sharedElement(
                                        state = rememberSharedContentState("app_logo"),
                                        animatedVisibilityScope = animatedScope,
                                    ),
                            ) {
                                Canvas(modifier = Modifier.fillMaxSize()) {
                                    drawCircle(color = Color(0xFF0F766E), style = Stroke(width = 6f))
                                    drawCircle(color = Color(0xFFF59E0B), radius = size.minDimension * 0.22f)
                                }
                            }
                            Text(
                                "拾光 Lost&Found",
                                style = MaterialTheme.typography.titleLarge,
                                modifier = Modifier.sharedElement(
                                    state = rememberSharedContentState("app_title"),
                                    animatedVisibilityScope = animatedScope,
                                ),
                            )
                        }
                    }
                },
                actions = {
                    BadgedBox(
                        badge = {
                            if (unread > 0) Badge { Text(unread.toString()) }
                        }
                    ) {
                        IconButton(onClick = onOpenNotifications) {
                            Icon(Icons.Default.Notifications, contentDescription = "通知")
                        }
                    }
                    IconButton(onClick = onOpenSettings) {
                        Icon(Icons.Default.Settings, contentDescription = "設定")
                    }
                },
            )
        },
    ) { pad ->
        Column(
            modifier = Modifier
                .padding(pad)
                .fillMaxSize()
                .verticalScroll(rememberScrollState())
                .padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                "您好，${session.displayName.ifBlank { session.username }}（${if (session.isAdmin) "管理員" else "失主"}）",
                style = MaterialTheme.typography.titleMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            AnimatedVisibility(visible = latestApk != null) {
                latestApk?.let { apk ->
                    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.secondaryContainer)) {
                        Row(
                            modifier = Modifier.fillMaxWidth().padding(14.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.SpaceBetween,
                        ) {
                            Row(modifier = Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                Icon(Icons.Default.SystemUpdate, contentDescription = null)
                                Column {
                                    Text("發現新版本 v${apk.version_name}", fontWeight = FontWeight.Bold)
                                    Text(apk.notes, style = MaterialTheme.typography.bodyMedium, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                }
                            }
                            Button(
                                onClick = { vm.downloadAndInstallApk(ctx) },
                                enabled = !downloadingApk,
                            ) {
                                Text(if (downloadingApk) "下載中" else "更新")
                            }
                        }
                    }
                }
            }

            // Top Quick-Search Pill (instant entry to SearchScreen)
            Surface(
                onClick = onOpenSearch,
                shape = RoundedCornerShape(25.dp),
                color = Color.White,
                border = BorderStroke(1.dp, Color(0xFFCBD5E1)),
                shadowElevation = 2.dp,
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxSize().padding(horizontal = 14.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    Icon(Icons.Default.Search, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                    Text(
                        "搜尋失物名稱、顏色或「喝水的」…",
                        style = MaterialTheme.typography.bodyMedium,
                        color = Color(0xFF94A3B8),
                        modifier = Modifier.weight(1f),
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                    Surface(color = Color(0xFFF0FDFA), shape = CircleShape) {
                        Icon(
                            Icons.Default.CameraAlt,
                            contentDescription = "拍照搜圖",
                            tint = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.padding(7.dp).size(17.dp),
                        )
                    }
                }
            }

            // 2-Column Bento Primary Actions (compact to elevate recent items above the fold)
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                if (session.isAdmin) {
                    BentoActionCard(
                        title = "掃描歸檔",
                        subtitle = if (retakes.isNotEmpty()) "${retakes.size} 件待補拍" else "拍照自動去背建檔",
                        containerColor = MaterialTheme.colorScheme.primary,
                        contentColor = Color.White,
                        icon = Icons.Default.CameraAlt,
                        animProgress = card1Anim.value,
                        onClick = onStartScan,
                        modifier = Modifier.weight(1f),
                    )
                } else {
                    BentoActionCard(
                        title = "失物招領",
                        subtitle = if (recent.isNotEmpty()) "${recent.size}+ 件待認領" else "以圖／關鍵字搜尋",
                        containerColor = MaterialTheme.colorScheme.primary,
                        contentColor = Color.White,
                        icon = Icons.Default.Search,
                        animProgress = card1Anim.value,
                        onClick = onOpenSearch,
                        modifier = Modifier.weight(1f),
                    )
                }
                BentoActionCard(
                    title = "遺失登記",
                    subtitle = "新物件入庫自動推播",
                    containerColor = Color(0xFF1E293B),
                    contentColor = Color.White,
                    icon = Icons.Default.PostAdd,
                    animProgress = card2Anim.value,
                    onClick = onOpenLostReport,
                    modifier = Modifier.weight(1f),
                )
            }

            if (session.isAdmin) {
                Surface(
                    onClick = onOpenClaimReview,
                    shape = RoundedCornerShape(16.dp),
                    color = Color.White,
                    border = BorderStroke(1.dp, if (pendingClaims > 0) MaterialTheme.colorScheme.primary else Color(0xFFE2E8F0)),
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Row(
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                            Icon(Icons.Default.FactCheck, contentDescription = null, tint = MaterialTheme.colorScheme.primary)
                            Column {
                                Text("管理員認領審核", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                                Text("核對失主特徵與審核領回申請", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                            }
                        }
                        if (pendingClaims > 0) {
                            Badge { Text("$pendingClaims") }
                        }
                    }
                }
            }

            if (session.isAdmin && retakes.isNotEmpty()) {
                Text("需補拍角度的物品（${retakes.size}）", style = MaterialTheme.typography.titleMedium, color = MaterialTheme.colorScheme.error)
                LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    items(retakes, key = { it.id }) { item ->
                        ElevatedCard(
                            modifier = Modifier.width(170.dp).clickable { onOpenRetakeItem(item.id) },
                        ) {
                            Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                                Text(item.subcategory ?: item.category ?: "待補拍物品", fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                Text("第 ${item.retake_count} 次補拍 • 點擊查看角度導引", style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.error)
                            }
                        }
                    }
                }
            }

            if (recent.isNotEmpty()) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("最新入庫待認領物品", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                    TextButton(onClick = onOpenSearch) { Text("查看全部") }
                }
                LazyRow(horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    items(recent, key = { it.id }) { item ->
                        val title = item.subcategory ?: item.category ?: item.caption?.take(12) ?: "待認領失物"
                        val primaryColor = item.colors.firstOrNull()
                        val swatchColor = homeColorSwatch(primaryColor)
                        Surface(
                            modifier = Modifier.width(156.dp).clickable { onOpenItemDetail(item.id) },
                            shape = RoundedCornerShape(16.dp),
                            color = Color.White,
                            border = BorderStroke(1.dp, Color(0xFFE2E8F0)),
                            shadowElevation = 1.dp,
                        ) {
                            Column {
                                Box(
                                    modifier = Modifier
                                        .fillMaxWidth()
                                        .aspectRatio(1f)
                                        .background(Color(0xFFF4F6F8))
                                        .padding(8.dp),
                                ) {
                                    AsyncImage(
                                        model = "${PLACEHOLDER_BASE_URL}api/items/${item.id}/files/thumb.jpg",
                                        contentDescription = title,
                                        contentScale = ContentScale.Fit,
                                        modifier = Modifier.fillMaxSize(),
                                    )
                                }
                                Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                                    Text(title, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold, maxLines = 1, overflow = TextOverflow.Ellipsis)
                                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                                        if (swatchColor != null) {
                                            Box(
                                                modifier = Modifier
                                                    .size(9.dp)
                                                    .clip(CircleShape)
                                                    .background(swatchColor)
                                                    .border(0.6.dp, Color(0x330F172A), CircleShape),
                                            )
                                        }
                                        Text(
                                            item.colors.joinToString(" / ").ifBlank { "查看物品照片" },
                                            style = MaterialTheme.typography.bodyMedium,
                                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                                            maxLines = 1,
                                            overflow = TextOverflow.Ellipsis,
                                        )
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun homeColorSwatch(name: String?): Color? = when (name) {
    "黑色" -> Color(0xFF1E293B)
    "白色" -> Color(0xFFF8FAFC)
    "灰色" -> Color(0xFF94A3B8)
    "銀色" -> Color(0xFFCBD5E1)
    "金色" -> Color(0xFFD4AF37)
    "紅色" -> Color(0xFFDC2626)
    "藍色" -> Color(0xFF2563EB)
    "綠色" -> Color(0xFF16A34A)
    "黃色" -> Color(0xFFEAB308)
    "橘色" -> Color(0xFFEA580C)
    "紫色" -> Color(0xFF9333EA)
    "粉紅色" -> Color(0xFFEC4899)
    "棕色" -> Color(0xFF78350F)
    "米色" -> Color(0xFFD6C4A2)
    else -> null
}

@Composable
private fun BentoActionCard(
    title: String,
    subtitle: String,
    containerColor: Color,
    contentColor: Color,
    icon: androidx.compose.ui.graphics.vector.ImageVector,
    animProgress: Float,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    ElevatedCard(
        onClick = onClick,
        colors = CardDefaults.elevatedCardColors(
            containerColor = containerColor,
            contentColor = contentColor,
        ),
        shape = RoundedCornerShape(20.dp),
        modifier = modifier.graphicsLayer {
            alpha = animProgress
            translationY = (1f - animProgress) * 32f
        },
    ) {
        Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
            Box(
                modifier = Modifier
                    .size(42.dp)
                    .clip(RoundedCornerShape(12.dp))
                    .background(Color.White.copy(alpha = 0.18f)),
                contentAlignment = Alignment.Center,
            ) {
                Icon(icon, contentDescription = null, modifier = Modifier.size(22.dp), tint = contentColor)
            }
            Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(title, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold, color = contentColor, maxLines = 1)
                Text(subtitle, style = MaterialTheme.typography.bodyMedium, color = contentColor.copy(alpha = 0.86f), maxLines = 2, overflow = TextOverflow.Ellipsis)
            }
        }
    }
}
