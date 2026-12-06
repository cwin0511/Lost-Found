package tw.lostfound.shiguang.ui.search

import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Spring
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.spring
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.ExperimentalFoundationApi
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.combinedClickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsPressedAsState
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material.icons.filled.Close
import androidx.compose.material.icons.filled.ImageSearch
import androidx.compose.material.icons.filled.KeyboardArrowDown
import androidx.compose.material.icons.filled.KeyboardArrowUp
import androidx.compose.material.icons.filled.PhotoCamera
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Search
import androidx.compose.material.icons.filled.Visibility
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.*
import java.io.File
import javax.inject.Inject

private val COLOR_SWATCH_MAP = mapOf(
    "黑色" to Color(0xFF1E293B),
    "白色" to Color(0xFFF8FAFC),
    "灰色" to Color(0xFF94A3B8),
    "銀色" to Color(0xFFCBD5E1),
    "金色" to Color(0xFFD4AF37),
    "紅色" to Color(0xFFDC2626),
    "藍色" to Color(0xFF2563EB),
    "深藍" to Color(0xFF1E3A8A),
    "綠色" to Color(0xFF16A34A),
    "黃色" to Color(0xFFEAB308),
    "橘色" to Color(0xFFEA580C),
    "紫色" to Color(0xFF9333EA),
    "粉紅色" to Color(0xFFEC4899),
    "棕色" to Color(0xFF78350F),
    "米色" to Color(0xFFD6C4A2),
)

@HiltViewModel
class SearchViewModel @Inject constructor(
    private val api: ApiService,
) : ViewModel() {

    private val _state = MutableStateFlow<SearchResponseDto?>(null)
    val state = _state.asStateFlow()

    private val _aiAssist = MutableStateFlow<AiAssistResponseDto?>(null)
    val aiAssist = _aiAssist.asStateFlow()

    private val _aiAssistLoading = MutableStateFlow(false)
    val aiAssistLoading = _aiAssistLoading.asStateFlow()

    private val _categories = MutableStateFlow<List<String>>(emptyList())
    val categories = _categories.asStateFlow()

    private val _colors = MutableStateFlow<List<String>>(emptyList())
    val colors = _colors.asStateFlow()

    private val _busy = MutableStateFlow(false)
    val busy = _busy.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    private var aiAssistJob: Job? = null

    init {
        viewModelScope.launch {
            runCatching { api.getCategories() }.onSuccess {
                _categories.value = it.categories
                _colors.value = it.colors
            }
            search(query = null, category = null, color = null)
        }
    }

    private fun triggerAiAssistIfNeeded(res: SearchResponseDto) {
        aiAssistJob?.cancel()
        if (!res.ai_assist_pending) {
            _aiAssistLoading.value = false
            return
        }
        _aiAssistLoading.value = true
        aiAssistJob = viewModelScope.launch {
            runCatching { api.aiAssistSearch(res.session_id) }
                .onSuccess { _aiAssist.value = it }
            _aiAssistLoading.value = false
        }
    }

    fun search(query: String?, category: String?, color: String?, keepAssist: Boolean = false) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            if (!keepAssist) {
                _aiAssist.value = null
            }
            runCatching {
                api.search(
                    SearchRequestDto(
                        query = query?.takeIf { it.isNotBlank() },
                        category = category,
                        color = color,
                    )
                )
            }
                .onSuccess {
                    _state.value = it
                    if (!keepAssist) triggerAiAssistIfNeeded(it)
                }
                .onFailure { _error.value = "搜尋失敗：${it.message}" }
            _busy.value = false
        }
    }

    fun searchByImage(bytes: ByteArray, query: String?) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            _aiAssist.value = null
            runCatching {
                val part = MultipartBody.Part.createFormData(
                    "file",
                    "query.jpg",
                    bytes.toRequestBody("image/jpeg".toMediaType()),
                )
                val qBody = query?.takeIf { it.isNotBlank() }?.toRequestBody("text/plain".toMediaType())
                api.searchImage(file = part, query = qBody)
            }
                .onSuccess {
                    _state.value = it
                    triggerAiAssistIfNeeded(it)
                }
                .onFailure { _error.value = "以圖搜圖失敗：${it.message}" }
            _busy.value = false
        }
    }

    fun answerQuestion(attribute: String, answer: String) {
        val sid = _state.value?.session_id ?: return
        viewModelScope.launch {
            _busy.value = true
            runCatching { api.answerNarrowing(sid, AnswerRequestDto(attribute, answer)) }
                .onSuccess { _state.value = it }
                .onFailure { _error.value = it.message }
            _busy.value = false
        }
    }

    fun stepBack() {
        val sid = _state.value?.session_id ?: return
        viewModelScope.launch {
            _busy.value = true
            runCatching { api.backNarrowing(sid) }
                .onSuccess { _state.value = it }
                .onFailure { _error.value = it.message }
            _busy.value = false
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun SearchScreen(
    onBack: () -> Unit,
    onOpenItem: (String) -> Unit,
    onOpenLostReport: () -> Unit = {},
    vm: SearchViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val haptic = LocalHapticFeedback.current
    val state by vm.state.collectAsState()
    val aiAssist by vm.aiAssist.collectAsState()
    val aiAssistLoading by vm.aiAssistLoading.collectAsState()
    val categories by vm.categories.collectAsState()
    val colors by vm.colors.collectAsState()
    val busy by vm.busy.collectAsState()
    val error by vm.error.collectAsState()

    var query by remember { mutableStateOf("") }
    var selectedCat by remember { mutableStateOf<String?>(null) }
    var selectedColor by remember { mutableStateOf<String?>(null) }
    var selectedKeywords by remember { mutableStateOf<Set<String>>(emptySet()) }
    var questionCollapsed by remember { mutableStateOf(false) }
    var showOther by remember { mutableStateOf(false) }
    var quickPeekItem by remember { mutableStateOf<ItemDto?>(null) }

    var pendingCameraFile by remember { mutableStateOf<File?>(null) }

    fun effectiveQuery(base: String = query, kws: Set<String> = selectedKeywords): String {
        val parts = mutableListOf<String>()
        if (base.isNotBlank()) parts.add(base.trim())
        kws.forEach { k -> if (!base.contains(k)) parts.add(k) }
        return parts.joinToString(" ")
    }

    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        val bytes = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return@rememberLauncherForActivityResult
        selectedKeywords = emptySet()
        vm.searchByImage(bytes, query)
    }

    val takePictureLauncher = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        val file = pendingCameraFile
        if (ok && file != null && file.isFile) {
            selectedKeywords = emptySet()
            vm.searchByImage(file.readBytes(), query)
        }
    }

    fun launchCameraSearch() {
        val dir = File(ctx.cacheDir, "search").apply { mkdirs() }
        val f = File(dir, "search_query.jpg")
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", f)
        pendingCameraFile = f
        takePictureLauncher.launch(uri)
    }

    val camPermLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) launchCameraSearch()
    }

    LaunchedEffect(state?.session_id, state?.extracted_keywords) {
        val kws = state?.extracted_keywords.orEmpty()
        if (kws.isNotEmpty()) {
            query = kws.joinToString(" ")
        }
    }

    if (quickPeekItem != null) {
        val peek = quickPeekItem!!
        Dialog(onDismissRequest = { quickPeekItem = null }) {
            Surface(
                shape = RoundedCornerShape(22.dp),
                color = MaterialTheme.colorScheme.surface,
                tonalElevation = 6.dp,
            ) {
                Column(modifier = Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(smartItemTitle(peek), style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
                        IconButton(onClick = { quickPeekItem = null }, modifier = Modifier.size(32.dp)) {
                            Icon(Icons.Default.Close, contentDescription = "關閉")
                        }
                    }
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .height(220.dp)
                            .clip(RoundedCornerShape(16.dp))
                            .background(Color(0xFFF4F6F8))
                            .padding(14.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        AsyncImage(
                            model = "${PLACEHOLDER_BASE_URL}api/items/${peek.id}/files/thumb.jpg",
                            contentDescription = smartItemTitle(peek),
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    }
                    if (!peek.caption.isNullOrBlank()) {
                        Text(peek.caption, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    Button(
                        onClick = {
                            quickPeekItem = null
                            onOpenItem(peek.id)
                        },
                        modifier = Modifier.fillMaxWidth(),
                    ) {
                        Text("查看詳情與申請認領")
                    }
                }
            }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("失物招領搜尋", fontWeight = FontWeight.Bold) },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                },
            )
        },
    ) { pad ->
        Column(modifier = Modifier.padding(pad).fillMaxSize().background(Color(0xFFF8FAFC))) {
            // 1. Unified 52dp Tactile Pill Search Bar
            Surface(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = 16.dp, vertical = 8.dp)
                    .height(52.dp),
                shape = RoundedCornerShape(26.dp),
                color = Color.White,
                border = BorderStroke(1.dp, Color(0xFFCBD5E1)),
                shadowElevation = 2.dp,
            ) {
                Row(
                    modifier = Modifier.fillMaxSize().padding(start = 14.dp, end = 6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    Icon(Icons.Default.Search, contentDescription = null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(20.dp))
                    Box(modifier = Modifier.weight(1f), contentAlignment = Alignment.CenterStart) {
                        if (query.isEmpty()) {
                            Text(
                                "輸入特徵，或「喝水的」讓 AI 聯想…",
                                style = MaterialTheme.typography.bodyMedium,
                                color = Color(0xFF94A3B8),
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                        BasicTextField(
                            value = query,
                            onValueChange = { query = it },
                            singleLine = true,
                            textStyle = TextStyle(fontSize = 14.sp, color = MaterialTheme.colorScheme.onSurface),
                            cursorBrush = SolidColor(MaterialTheme.colorScheme.primary),
                            keyboardOptions = KeyboardOptions(imeAction = ImeAction.Search),
                            keyboardActions = KeyboardActions(onSearch = {
                                selectedKeywords = emptySet()
                                vm.search(query, selectedCat, selectedColor)
                            }),
                            modifier = Modifier.fillMaxWidth(),
                        )
                    }
                    if (query.isNotEmpty()) {
                        IconButton(
                            onClick = {
                                query = ""
                                selectedKeywords = emptySet()
                                vm.search(null, selectedCat, selectedColor)
                            },
                            modifier = Modifier.size(30.dp),
                        ) {
                            Icon(Icons.Default.Close, contentDescription = "清除", modifier = Modifier.size(16.dp))
                        }
                    }
                    IconButton(
                        onClick = {
                            if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                                launchCameraSearch()
                            } else {
                                camPermLauncher.launch(Manifest.permission.CAMERA)
                            }
                        },
                        modifier = Modifier.size(36.dp).clip(CircleShape).background(Color(0xFFF1F5F9)),
                    ) {
                        Icon(Icons.Default.PhotoCamera, contentDescription = "拍照搜圖", tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(18.dp))
                    }
                    IconButton(
                        onClick = { imagePicker.launch("image/*") },
                        modifier = Modifier.size(36.dp).clip(CircleShape).background(Color(0xFFF1F5F9)),
                    ) {
                        Icon(Icons.Default.ImageSearch, contentDescription = "相簿搜圖", tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(18.dp))
                    }
                    Button(
                        onClick = {
                            selectedKeywords = emptySet()
                            vm.search(query, selectedCat, selectedColor)
                        },
                        enabled = !busy,
                        shape = RoundedCornerShape(20.dp),
                        contentPadding = PaddingValues(horizontal = 14.dp, vertical = 0.dp),
                        modifier = Modifier.height(38.dp),
                    ) {
                        Text("搜尋", fontSize = 13.sp)
                    }
                }
            }

            // 2. Empty-state scenario inspirations
            AnimatedVisibility(visible = query.isBlank()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(horizontal = 16.dp, vertical = 2.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    listOf("喝水的", "裝卡片的", "聽音樂的", "黑色杯子").forEach { scenario ->
                        SuggestionChip(
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                query = scenario
                                selectedKeywords = emptySet()
                                vm.search(scenario, selectedCat, selectedColor)
                            },
                            label = { Text(scenario, fontSize = 12.5.sp) },
                            colors = SuggestionChipDefaults.suggestionChipColors(
                                containerColor = Color(0xFFFFFBEB),
                                labelColor = Color(0xFF92400E),
                            ),
                            border = BorderStroke(1.dp, Color(0xFFFDE68A)),
                        )
                    }
                }
            }

            // 3. Category filter rail + reset chip
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp, vertical = 2.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                if (selectedCat != null || selectedColor != null || selectedKeywords.isNotEmpty()) {
                    AssistChip(
                        onClick = {
                            selectedCat = null
                            selectedColor = null
                            selectedKeywords = emptySet()
                            vm.search(query.takeIf { it.isNotBlank() }, null, null)
                        },
                        label = { Text("重設條件", fontSize = 12.sp) },
                        leadingIcon = { Icon(Icons.Default.Close, contentDescription = null, modifier = Modifier.size(14.dp)) },
                    )
                }
                categories.forEach { cat ->
                    FilterChip(
                        selected = selectedCat == cat,
                        onClick = {
                            haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                            selectedCat = if (selectedCat == cat) null else cat
                            vm.search(effectiveQuery(), selectedCat, selectedColor, keepAssist = true)
                        },
                        label = { Text(cat) },
                    )
                }
            }

            // 3b. Visual Color Swatch filter rail
            if (colors.isNotEmpty()) {
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .horizontalScroll(rememberScrollState())
                        .padding(horizontal = 16.dp, vertical = 2.dp),
                    horizontalArrangement = Arrangement.spacedBy(7.dp),
                ) {
                    colors.forEach { col ->
                        val swatch = COLOR_SWATCH_MAP[col] ?: Color(0xFF94A3B8)
                        FilterChip(
                            selected = selectedColor == col,
                            onClick = {
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                selectedColor = if (selectedColor == col) null else col
                                vm.search(effectiveQuery(), selectedCat, selectedColor, keepAssist = true)
                            },
                            leadingIcon = {
                                Box(
                                    modifier = Modifier
                                        .size(11.dp)
                                        .clip(CircleShape)
                                        .background(swatch)
                                        .border(0.7.dp, Color(0x330F172A), CircleShape),
                                )
                            },
                            label = { Text(col, fontSize = 12.5.sp) },
                        )
                    }
                }
            }

            if (busy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            if (error != null) {
                Text(error.orEmpty(), color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(horizontal = 16.dp, vertical = 6.dp))
            }

            val items = state?.items.orEmpty()
            val others = state?.other_possible.orEmpty()
            val activeQuestion = state?.next_question ?: aiAssist?.ai_question
            val answeredSteps = state?.answered_steps.orEmpty()

            LazyVerticalGrid(
                columns = GridCells.Fixed(2),
                contentPadding = PaddingValues(16.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                // 4. Stage 2 AI Suggestion Deck
                if (aiAssistLoading || aiAssist != null) {
                    item(span = { GridItemSpan(2) }) {
                        AiSuggestionDeck(
                            loading = aiAssistLoading,
                            assist = aiAssist,
                            selectedCat = selectedCat,
                            selectedKeywords = selectedKeywords,
                            onSelectCategory = { cat ->
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                selectedCat = if (selectedCat == cat) null else cat
                                vm.search(effectiveQuery(), selectedCat, selectedColor, keepAssist = true)
                            },
                            onToggleKeyword = { kw ->
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                selectedKeywords = if (kw in selectedKeywords) selectedKeywords - kw else selectedKeywords + kw
                                vm.search(effectiveQuery(query, selectedKeywords), selectedCat, selectedColor, keepAssist = true)
                            },
                        )
                    }
                }

                // 5. Inline Progressive Question Card
                if (activeQuestion != null || answeredSteps.isNotEmpty()) {
                    item(span = { GridItemSpan(2) }) {
                        InlineProgressiveQuestionCard(
                            question = activeQuestion,
                            answeredSteps = answeredSteps,
                            remainingCount = items.size,
                            canBack = state?.can_back == true,
                            collapsed = questionCollapsed,
                            busy = busy,
                            onToggleCollapse = { questionCollapsed = !questionCollapsed },
                            onBackStep = { vm.stepBack() },
                            onAnswer = { attr, opt ->
                                haptic.performHapticFeedback(HapticFeedbackType.TextHandleMove)
                                if (attr == "ai_keyword") {
                                    if (opt != "不確定") {
                                        selectedKeywords = selectedKeywords + opt
                                        vm.search(effectiveQuery(query, selectedKeywords), selectedCat, selectedColor, keepAssist = true)
                                    }
                                } else {
                                    vm.answerQuestion(attr, opt)
                                }
                            },
                        )
                    }
                }

                // Results count header
                item(span = { GridItemSpan(2) }) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(
                            "高吻合候選 ${items.size} 件",
                            style = MaterialTheme.typography.labelMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        if (selectedKeywords.isNotEmpty()) {
                            Text(
                                "已套用 ${selectedKeywords.size} 個 AI 關鍵字",
                                style = MaterialTheme.typography.labelMedium,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }
                    }
                }

                if (busy && items.isEmpty()) {
                    items(4) {
                        SearchSkeletonCard()
                    }
                } else if (!busy && items.isEmpty() && others.isEmpty()) {
                    item(span = { GridItemSpan(2) }) {
                        Surface(
                            shape = RoundedCornerShape(18.dp),
                            color = Color.White,
                            border = BorderStroke(1.dp, Color(0xFFE2E8F0)),
                            modifier = Modifier.fillMaxWidth().padding(vertical = 8.dp),
                        ) {
                            Column(
                                modifier = Modifier.padding(22.dp),
                                horizontalAlignment = Alignment.CenterHorizontally,
                                verticalArrangement = Arrangement.spacedBy(10.dp),
                            ) {
                                Text("找不到完全相符的失物", style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                                Text(
                                    "可放寬顏色或分類篩選，或立即填寫遺失登記，新失物入庫時系統會自動為你比對推播。",
                                    style = MaterialTheme.typography.bodyMedium,
                                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                                )
                                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                                    OutlinedButton(onClick = {
                                        query = ""
                                        selectedCat = null
                                        selectedColor = null
                                        selectedKeywords = emptySet()
                                        vm.search(null, null, null)
                                    }) { Text("清除篩選條件") }
                                    Button(onClick = onOpenLostReport) { Text("登記遺失通知") }
                                }
                            }
                        }
                    }
                } else {
                    items(items, key = { it.id }) { item ->
                        SearchItemCard(
                            item = item,
                            onClick = { onOpenItem(item.id) },
                            onQuickPeek = { quickPeekItem = item },
                        )
                    }
                }

                if (others.isNotEmpty()) {
                    item(span = { GridItemSpan(2) }) {
                        OutlinedButton(
                            onClick = { showOther = !showOther },
                            modifier = Modifier.fillMaxWidth(),
                            shape = RoundedCornerShape(12.dp),
                        ) {
                            Text(if (showOther) "收合其他可能（${others.size} 件）" else "展開其他可能（${others.size} 件）")
                        }
                    }
                    if (showOther) {
                        items(others, key = { "other_${it.id}" }) { item ->
                            SearchItemCard(
                                item = item,
                                onClick = { onOpenItem(item.id) },
                                onQuickPeek = { quickPeekItem = item },
                            )
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun AiSuggestionDeck(
    loading: Boolean,
    assist: AiAssistResponseDto?,
    selectedCat: String?,
    selectedKeywords: Set<String>,
    onSelectCategory: (String) -> Unit,
    onToggleKeyword: (String) -> Unit,
) {
    AnimatedVisibility(
        visible = loading || assist != null,
        enter = fadeIn() + expandVertically(),
        exit = fadeOut() + shrinkVertically(),
    ) {
        if (loading) {
            Surface(
                shape = RoundedCornerShape(14.dp),
                color = Color(0xFFFFFBEB),
                border = BorderStroke(1.dp, Color(0xFFFDE68A)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Row(
                    modifier = Modifier.padding(horizontal = 12.dp, vertical = 10.dp),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = Color(0xFFD97706))
                    Text("AI 正在聯想可能物品分類與關鍵字…", style = MaterialTheme.typography.bodyMedium, color = Color(0xFF92400E), fontWeight = FontWeight.SemiBold)
                }
            }
        } else if (assist != null && (assist.suggested_categories.isNotEmpty() || assist.suggested_keywords.isNotEmpty())) {
            Surface(
                shape = RoundedCornerShape(16.dp),
                color = Color.White,
                border = BorderStroke(1.dp, Color(0xFFCBD5E1)),
                modifier = Modifier.fillMaxWidth(),
            ) {
                Column(modifier = Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Row(
                        modifier = Modifier.fillMaxWidth(),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Icon(Icons.Default.AutoAwesome, contentDescription = null, tint = MaterialTheme.colorScheme.primary, modifier = Modifier.size(16.dp))
                            Text("AI 關鍵字分類聯想", style = MaterialTheme.typography.labelLarge, fontWeight = FontWeight.Bold, color = MaterialTheme.colorScheme.primary)
                        }
                        if (assist.provider_badge.isNotBlank()) {
                            Surface(color = Color(0xFFF0FDFA), shape = RoundedCornerShape(99.dp), border = BorderStroke(1.dp, Color(0xFF99F6E4))) {
                                Text(assist.provider_badge, modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp), fontSize = 11.sp, color = Color(0xFF115E59))
                            }
                        }
                    }
                    if (assist.intent_hint.isNotBlank()) {
                        Text(assist.intent_hint, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        assist.suggested_categories.forEach { cat ->
                            val sel = selectedCat == cat
                            FilterChip(
                                selected = sel,
                                onClick = { onSelectCategory(cat) },
                                label = { Text("分類：$cat", fontSize = 12.sp) },
                            )
                        }
                        assist.suggested_keywords.forEach { kw ->
                            val sel = kw in selectedKeywords
                            FilterChip(
                                selected = sel,
                                onClick = { onToggleKeyword(kw) },
                                label = { Text(if (sel) "✓ $kw" else "+ $kw", fontSize = 12.sp) },
                                colors = FilterChipDefaults.filterChipColors(
                                    selectedContainerColor = Color(0xFFFEF3C7),
                                    selectedLabelColor = Color(0xFF92400E),
                                ),
                            )
                        }
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun InlineProgressiveQuestionCard(
    question: NarrowQuestionDto?,
    answeredSteps: List<AnsweredStepDto>,
    remainingCount: Int,
    canBack: Boolean,
    collapsed: Boolean,
    busy: Boolean,
    onToggleCollapse: () -> Unit,
    onBackStep: () -> Unit,
    onAnswer: (String, String) -> Unit,
) {
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = Color.White,
        border = BorderStroke(1.5.dp, Color(0xFF99F6E4)),
        shadowElevation = 2.dp,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column(modifier = Modifier.padding(13.dp), verticalArrangement = Arrangement.spacedBy(9.dp)) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.SpaceBetween,
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Surface(color = Color(0xFFCCFBF1), shape = RoundedCornerShape(99.dp)) {
                    Text(
                        if (question != null) "縮小範圍 · 第 ${answeredSteps.size + 1} 題 · 剩 $remainingCount 件"
                        else "已鎖定至 $remainingCount 件高吻合",
                        modifier = Modifier.padding(horizontal = 10.dp, vertical = 3.dp),
                        fontSize = 11.5.sp,
                        fontWeight = FontWeight.Bold,
                        color = Color(0xFF115E59),
                    )
                }
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (canBack) {
                        TextButton(onClick = onBackStep, enabled = !busy, contentPadding = PaddingValues(horizontal = 6.dp)) {
                            Icon(Icons.Default.Refresh, contentDescription = null, modifier = Modifier.size(15.dp))
                            Spacer(Modifier.width(3.dp))
                            Text("上一題", fontSize = 12.sp)
                        }
                    }
                    if (question != null) {
                        IconButton(onClick = onToggleCollapse, modifier = Modifier.size(28.dp)) {
                            Icon(
                                if (collapsed) Icons.Default.KeyboardArrowDown else Icons.Default.KeyboardArrowUp,
                                contentDescription = if (collapsed) "展開" else "收合",
                            )
                        }
                    }
                }
            }

            if (answeredSteps.isNotEmpty()) {
                FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    answeredSteps.forEach { st ->
                        Surface(color = Color(0xFFF1F5F9), shape = RoundedCornerShape(99.dp)) {
                            Text("✓ ${st.answer}", modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp), fontSize = 11.sp, color = Color(0xFF475569))
                        }
                    }
                }
            }

            if (question != null && !collapsed) {
                AnimatedContent(targetState = question, label = "questionTransition") { q ->
                    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                        Text(q.question, style = MaterialTheme.typography.titleMedium, fontWeight = FontWeight.Bold)
                        FlowRow(
                            horizontalArrangement = Arrangement.spacedBy(7.dp),
                            verticalArrangement = Arrangement.spacedBy(7.dp),
                        ) {
                            q.options.forEach { opt ->
                                val isSkip = opt == "不確定"
                                val swatch = if (q.attribute == "primary_color") COLOR_SWATCH_MAP[opt] else null
                                OutlinedButton(
                                    onClick = { onAnswer(q.attribute, opt) },
                                    enabled = !busy,
                                    shape = RoundedCornerShape(10.dp),
                                    contentPadding = PaddingValues(horizontal = 11.dp, vertical = 6.dp),
                                    colors = ButtonDefaults.outlinedButtonColors(
                                        containerColor = if (isSkip) Color.White else Color(0xFFF8FAFC),
                                        contentColor = if (isSkip) MaterialTheme.colorScheme.onSurfaceVariant else MaterialTheme.colorScheme.onSurface,
                                    ),
                                ) {
                                    if (swatch != null) {
                                        Box(
                                            modifier = Modifier
                                                .size(10.dp)
                                                .clip(CircleShape)
                                                .background(swatch)
                                                .border(0.8.dp, Color(0x330F172A), CircleShape)
                                        )
                                        Spacer(Modifier.width(6.dp))
                                    }
                                    Text(opt, fontSize = 12.5.sp, fontWeight = if (isSkip) FontWeight.Normal else FontWeight.SemiBold)
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

private fun smartItemTitle(item: ItemDto): String {
    if (!item.subcategory.isNullOrBlank()) return item.subcategory
    if (!item.brand_text.isNullOrBlank() && !item.category.isNullOrBlank()) return "${item.brand_text} ${item.category}"
    if (!item.category.isNullOrBlank()) {
        val c = item.colors.firstOrNull().orEmpty()
        return if (c.isNotBlank()) "$c${item.category}" else item.category
    }
    if (!item.caption.isNullOrBlank()) return item.caption.take(14)
    val c = item.colors.firstOrNull().orEmpty()
    return if (c.isNotBlank()) "${c}物品" else "待認領失物"
}

@OptIn(ExperimentalFoundationApi::class)
@Composable
private fun SearchItemCard(
    item: ItemDto,
    onClick: () -> Unit,
    onQuickPeek: () -> Unit,
) {
    val interactionSource = remember { MutableInteractionSource() }
    val pressed by interactionSource.collectIsPressedAsState()
    val scale by animateFloatAsState(
        targetValue = if (pressed) 0.96f else 1f,
        animationSpec = spring(stiffness = Spring.StiffnessMediumLow),
        label = "cardPress",
    )
    val primaryColor = item.colors.firstOrNull()
    val swatch = primaryColor?.let { COLOR_SWATCH_MAP[it] } ?: Color(0xFF94A3B8)

    Surface(
        modifier = Modifier
            .fillMaxWidth()
            .graphicsLayer { scaleX = scale; scaleY = scale }
            .clip(RoundedCornerShape(16.dp))
            .combinedClickable(
                interactionSource = interactionSource,
                indication = null,
                onClick = onClick,
                onLongClick = onQuickPeek,
            ),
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
                    .padding(10.dp),
            ) {
                AsyncImage(
                    model = "${PLACEHOLDER_BASE_URL}api/items/${item.id}/files/thumb.jpg",
                    contentDescription = smartItemTitle(item),
                    contentScale = ContentScale.Fit,
                    modifier = Modifier.fillMaxSize(),
                )
                if (item.similarity != null) {
                    Surface(
                        color = MaterialTheme.colorScheme.primary.copy(alpha = 0.92f),
                        shape = RoundedCornerShape(99.dp),
                        modifier = Modifier.align(Alignment.TopEnd),
                    ) {
                        Text(
                            "${(item.similarity * 100).toInt()}%",
                            color = Color.White,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                            modifier = Modifier.padding(horizontal = 7.dp, vertical = 2.dp),
                        )
                    }
                }
                IconButton(
                    onClick = onQuickPeek,
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .size(28.dp)
                        .clip(CircleShape)
                        .background(Color.White.copy(alpha = 0.92f)),
                ) {
                    Icon(Icons.Default.Visibility, contentDescription = "快速預覽", tint = Color(0xFF334155), modifier = Modifier.size(15.dp))
                }
            }
            Column(modifier = Modifier.padding(horizontal = 10.dp, vertical = 9.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(
                    smartItemTitle(item),
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                        if (!primaryColor.isNullOrBlank()) {
                            Box(
                                modifier = Modifier
                                    .size(9.dp)
                                    .clip(CircleShape)
                                    .background(swatch)
                                    .border(0.6.dp, Color(0x330F172A), CircleShape),
                            )
                            Text(primaryColor, fontSize = 11.5.sp, color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1)
                        }
                    }
                    if (item.location_name.isNotBlank()) {
                        Text(
                            item.location_name.substringBefore(" "),
                            fontSize = 11.5.sp,
                            fontWeight = FontWeight.SemiBold,
                            color = MaterialTheme.colorScheme.primary,
                            maxLines = 1,
                            overflow = TextOverflow.Ellipsis,
                        )
                    }
                }
            }
        }
    }
}


@Composable
private fun SearchSkeletonCard() {
    Surface(
        shape = RoundedCornerShape(16.dp),
        color = Color.White,
        border = BorderStroke(1.dp, Color(0xFFE2E8F0)),
        modifier = Modifier.fillMaxWidth(),
    ) {
        Column {
            Box(modifier = Modifier.fillMaxWidth().aspectRatio(1f).background(Color(0xFFF1F5F9)))
            Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Box(modifier = Modifier.fillMaxWidth(0.7f).height(14.dp).clip(RoundedCornerShape(4.dp)).background(Color(0xFFE2E8F0)))
                Box(modifier = Modifier.fillMaxWidth(0.45f).height(11.dp).clip(RoundedCornerShape(4.dp)).background(Color(0xFFF1F5F9)))
            }
        }
    }
}
