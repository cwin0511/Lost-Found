package tw.lostfound.shiguang.ui.detail

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.gestures.calculatePan
import androidx.compose.foundation.gestures.calculateZoom
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.HorizontalPager
import androidx.compose.foundation.pager.rememberPagerState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.ChevronLeft
import androidx.compose.material.icons.filled.ChevronRight
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.VerifiedUser
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.ItemDto
import tw.lostfound.shiguang.core.prefs.AppPrefs
import tw.lostfound.shiguang.core.prefs.SessionState
import javax.inject.Inject

@HiltViewModel
class ItemDetailViewModel @Inject constructor(
    private val api: ApiService,
    prefs: AppPrefs,
) : ViewModel() {

    val sessionState = prefs.sessionState

    private val _item = MutableStateFlow<ItemDto?>(null)
    val item = _item.asStateFlow()

    private val _deleting = MutableStateFlow(false)
    val deleting = _deleting.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    fun load(itemId: String) {
        viewModelScope.launch {
            _error.value = null
            runCatching { api.getItem(itemId) }
                .onSuccess { _item.value = it }
                .onFailure { _error.value = "載入失敗：${it.message}" }
        }
    }

    fun deleteItem(itemId: String, onSuccess: () -> Unit) {
        viewModelScope.launch {
            _deleting.value = true
            _error.value = null
            runCatching { api.deleteItem(itemId) }
                .onSuccess { onSuccess() }
                .onFailure { _error.value = "移除失敗：${it.message}" }
            _deleting.value = false
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun ItemDetailScreen(
    itemId: String,
    onBack: () -> Unit,
    onStartClaim: (String) -> Unit,
    vm: ItemDetailViewModel = hiltViewModel(),
) {
    val item by vm.item.collectAsState()
    val error by vm.error.collectAsState()
    val deleting by vm.deleting.collectAsState()
    val session by vm.sessionState.collectAsState(initial = SessionState())
    var showDeleteConfirm by remember { mutableStateOf(false) }

    LaunchedEffect(itemId) { vm.load(itemId) }

    if (showDeleteConfirm) {
        AlertDialog(
            onDismissRequest = { if (!deleting) showDeleteConfirm = false },
            title = { Text("永久移除失物") },
            text = { Text("確定要永久移除此物品及其所有照片與索引嗎？此動作無法復原。") },
            confirmButton = {
                Button(
                    onClick = {
                        vm.deleteItem(itemId) {
                            showDeleteConfirm = false
                            onBack()
                        }
                    },
                    enabled = !deleting,
                    colors = ButtonDefaults.buttonColors(containerColor = MaterialTheme.colorScheme.error),
                ) {
                    Text(if (deleting) "移除中..." else "確認移除")
                }
            },
            dismissButton = {
                TextButton(onClick = { showDeleteConfirm = false }, enabled = !deleting) {
                    Text("取消")
                }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = {
                    Text(
                        item?.subcategory ?: item?.category ?: "物品照片"
                    )
                },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                },
                actions = {
                    if (session.isAdmin && item != null) {
                        IconButton(onClick = { showDeleteConfirm = true }, enabled = !deleting) {
                            Icon(Icons.Default.Delete, contentDescription = "永久移除物品", tint = MaterialTheme.colorScheme.error)
                        }
                    }
                },
            )
        },
        bottomBar = {
            val canClaim = item?.status == "available"
            Surface(shadowElevation = 8.dp) {
                Box(modifier = Modifier.fillMaxWidth().padding(16.dp)) {
                    Button(
                        onClick = { onStartClaim(itemId) },
                        enabled = canClaim,
                        modifier = Modifier.fillMaxWidth().height(50.dp),
                    ) {
                        Icon(Icons.Default.VerifiedUser, contentDescription = null)
                        Spacer(Modifier.width(8.dp))
                        Text(if (canClaim) "申請認領此物品" else "目前狀態（${item?.status ?: ""}）不可認領")
                    }
                }
            }
        },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()),
        ) {
            val fallbackPhoto = if (item?.render_mode == "photo") "photo.png" else "thumb.jpg"
            val photoFiles = item?.photos.orEmpty().ifEmpty { listOf(fallbackPhoto) }
            val pagerState = rememberPagerState(pageCount = { photoFiles.size })
            val scope = rememberCoroutineScope()
            var isZoomed by remember { mutableStateOf(false) }
            Box(modifier = Modifier.fillMaxWidth().height(340.dp).background(Color(0xFFF4F6F8))) {
                HorizontalPager(
                    state = pagerState,
                    userScrollEnabled = !isZoomed,
                    modifier = Modifier.fillMaxSize(),
                ) { page ->
                    val fileName = photoFiles[page]
                    var scale by remember(fileName) { mutableFloatStateOf(1f) }
                    var panX by remember(fileName) { mutableFloatStateOf(0f) }
                    var panY by remember(fileName) { mutableFloatStateOf(0f) }
                    LaunchedEffect(scale) {
                        if (pagerState.currentPage == page) isZoomed = scale > 1.05f
                    }
                    Box(
                        modifier = Modifier
                            .fillMaxSize()
                            .padding(14.dp)
                            .pointerInput(fileName) {
                                awaitEachGesture {
                                    awaitFirstDown(requireUnconsumed = false)
                                    do {
                                        val event = awaitPointerEvent()
                                        val pressedCount = event.changes.count { it.pressed }
                                        // Only intercept gesture when pinching (>=2 fingers) or already zoomed in;
                                        // single-finger swipes at scale=1f pass unobstructed to HorizontalPager!
                                        if (pressedCount >= 2 || scale > 1.05f) {
                                            val zoom = event.calculateZoom()
                                            val pan = event.calculatePan()
                                            val nextScale = (scale * zoom).coerceIn(1f, 2.5f)
                                            scale = nextScale
                                            isZoomed = nextScale > 1.05f
                                            if (nextScale > 1.05f) {
                                                panX = (panX + pan.x).coerceIn(-360f, 360f)
                                                panY = (panY + pan.y).coerceIn(-360f, 360f)
                                            } else {
                                                panX = 0f
                                                panY = 0f
                                            }
                                            event.changes.forEach { it.consume() }
                                        }
                                    } while (event.changes.any { it.pressed })
                                }
                            }
                            .pointerInput(fileName) {
                                detectTapGestures(onDoubleTap = {
                                    if (scale > 1.05f) {
                                        scale = 1f
                                        panX = 0f
                                        panY = 0f
                                        isZoomed = false
                                    } else {
                                        scale = 1.8f
                                        isZoomed = true
                                    }
                                })
                            },
                        contentAlignment = Alignment.Center,
                    ) {
                        AsyncImage(
                            model = "${PLACEHOLDER_BASE_URL}api/items/$itemId/files/$fileName",
                            contentDescription = "物品多角度照片",
                            contentScale = ContentScale.Fit,
                            modifier = Modifier
                                .fillMaxSize()
                                .graphicsLayer {
                                    scaleX = scale
                                    scaleY = scale
                                    translationX = panX
                                    translationY = panY
                                },
                        )
                    }
                }
                if (photoFiles.size > 1) {
                    if (pagerState.currentPage > 0) {
                        IconButton(
                            onClick = { scope.launch { pagerState.animateScrollToPage(pagerState.currentPage - 1) } },
                            modifier = Modifier
                                .align(Alignment.CenterStart)
                                .padding(start = 8.dp)
                                .size(38.dp)
                                .clip(CircleShape)
                                .background(Color(0x99FFFFFF)),
                        ) {
                            Icon(Icons.Default.ChevronLeft, contentDescription = "上一張", tint = Color(0xFF0F172A))
                        }
                    }
                    if (pagerState.currentPage < photoFiles.size - 1) {
                        IconButton(
                            onClick = { scope.launch { pagerState.animateScrollToPage(pagerState.currentPage + 1) } },
                            modifier = Modifier
                                .align(Alignment.CenterEnd)
                                .padding(end = 8.dp)
                                .size(38.dp)
                                .clip(CircleShape)
                                .background(Color(0x99FFFFFF)),
                        ) {
                            Icon(Icons.Default.ChevronRight, contentDescription = "下一張", tint = Color(0xFF0F172A))
                        }
                    }
                    Surface(
                        color = Color(0xCC0F172A),
                        shape = RoundedCornerShape(99.dp),
                        modifier = Modifier.align(Alignment.TopEnd).padding(12.dp),
                    ) {
                        Text(
                            "${pagerState.currentPage + 1} / ${photoFiles.size}",
                            color = Color.White,
                            style = MaterialTheme.typography.labelMedium,
                            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
                        )
                    }
                    Row(
                        modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 10.dp),
                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                    ) {
                        repeat(photoFiles.size) { idx ->
                            val active = idx == pagerState.currentPage
                            Box(
                                modifier = Modifier
                                    .size(if (active) 8.dp else 6.dp)
                                    .clip(CircleShape)
                                    .background(if (active) MaterialTheme.colorScheme.primary else Color(0xFFCBD5E1)),
                            )
                        }
                    }
                }
                Surface(
                    color = Color.White.copy(alpha = 0.88f),
                    shape = RoundedCornerShape(99.dp),
                    modifier = Modifier.align(Alignment.BottomEnd).padding(10.dp),
                ) {
                    Text(
                        if (photoFiles.size > 1) "左右滑動翻頁 · 雙擊縮放" else "雙指或雙擊縮放檢視",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 3.dp),
                    )
                }
            }

            if (error != null) {
                Text(error.orEmpty(), color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(12.dp))
            }

            item?.let { itDto ->
                Column(modifier = Modifier.padding(18.dp), verticalArrangement = Arrangement.spacedBy(12.dp)) {
                    Row(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalAlignment = Alignment.CenterVertically) {
                        AssistChip(onClick = {}, label = { Text(itDto.category ?: "未分類") })
                        itDto.subcategory?.let { sub -> AssistChip(onClick = {}, label = { Text(sub) }) }
                        if (itDto.is_sensitive) {
                            AssistChip(onClick = {}, label = { Text("已模糊敏感個資") })
                        }
                    }

                    Text(
                        itDto.caption ?: if (itDto.is_sensitive) "此物品包含個人證件資訊，細節已自動隱藏，請直接申請認領核對。" else "尚無描述",
                        style = MaterialTheme.typography.bodyLarge,
                    )

                    if (itDto.colors.isNotEmpty()) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            itDto.colors.forEach { cname ->
                                Surface(
                                    color = Color(0xFFF8FAFC),
                                    shape = RoundedCornerShape(99.dp),
                                    border = BorderStroke(1.dp, Color(0xFFE2E8F0)),
                                ) {
                                    Row(
                                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 5.dp),
                                        verticalAlignment = Alignment.CenterVertically,
                                        horizontalArrangement = Arrangement.spacedBy(6.dp),
                                    ) {
                                        Box(
                                            modifier = Modifier
                                                .size(10.dp)
                                                .clip(CircleShape)
                                                .background(detailColorSwatch(cname))
                                                .border(0.6.dp, Color(0x330F172A), CircleShape),
                                        )
                                        Text(cname, style = MaterialTheme.typography.labelMedium)
                                    }
                                }
                            }
                        }
                    }

                    ElevatedCard(modifier = Modifier.fillMaxWidth(), shape = RoundedCornerShape(14.dp)) {
                        Column(modifier = Modifier.padding(14.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            DetailRow("顏色", itDto.colors.joinToString("、").ifBlank { "未知" })
                            DetailRow("材質", itDto.material ?: "未知")
                            DetailRow("拾獲時間", itDto.found_at?.take(16)?.replace("T", " ") ?: "未知")
                            if (itDto.brand_text != null) DetailRow("品牌標誌", itDto.brand_text)
                            itDto.dims_cm?.let { d ->
                                DetailRow("預估尺寸", "${d.length ?: "?"} × ${d.width ?: "?"} × ${d.height ?: "?"} cm")
                            }
                            if (itDto.storage_slot != null) DetailRow("保管位置", itDto.storage_slot)
                        }
                    }

                    if (itDto.tags.isNotEmpty()) {
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                            itDto.tags.forEach { tg ->
                                Surface(
                                    color = Color(0xFFF1F5F9),
                                    shape = RoundedCornerShape(8.dp),
                                ) {
                                    Text(
                                        "#$tg",
                                        style = MaterialTheme.typography.labelMedium,
                                        color = Color(0xFF475569),
                                        modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp),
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

@Composable
private fun DetailRow(label: String, value: String) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
        Text(value, fontWeight = FontWeight.Medium, style = MaterialTheme.typography.bodyMedium)
    }
}

private fun detailColorSwatch(name: String): Color = when (name) {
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
    else -> Color(0xFF94A3B8)
}
