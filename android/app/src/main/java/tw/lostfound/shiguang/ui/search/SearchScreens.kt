package tw.lostfound.shiguang.ui.search

import android.Manifest
import android.content.pm.PackageManager
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.grid.GridCells
import androidx.compose.foundation.lazy.grid.GridItemSpan
import androidx.compose.foundation.lazy.grid.LazyVerticalGrid
import androidx.compose.foundation.lazy.grid.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.FilterList
import androidx.compose.material.icons.filled.ImageSearch
import androidx.compose.material.icons.filled.PhotoCamera
import androidx.compose.material.icons.filled.QuestionAnswer
import androidx.compose.material.icons.filled.Search
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import java.io.File
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.RequestBody.Companion.toRequestBody
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.*
import javax.inject.Inject

@HiltViewModel
class SearchViewModel @Inject constructor(
    private val api: ApiService,
) : ViewModel() {

    private val _state = MutableStateFlow<SearchResponseDto?>(null)
    val state = _state.asStateFlow()

    private val _categories = MutableStateFlow<List<String>>(emptyList())
    val categories = _categories.asStateFlow()

    private val _colors = MutableStateFlow<List<String>>(emptyList())
    val colors = _colors.asStateFlow()

    private val _busy = MutableStateFlow(false)
    val busy = _busy.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    init {
        viewModelScope.launch {
            runCatching { api.getCategories() }.onSuccess {
                _categories.value = it.categories
                _colors.value = it.colors
            }
            search(query = null, category = null, color = null)
        }
    }

    fun search(query: String?, category: String?, color: String?) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            runCatching {
                api.search(
                    SearchRequestDto(
                        query = query?.takeIf { it.isNotBlank() },
                        category = category,
                        color = color,
                    )
                )
            }
                .onSuccess { _state.value = it }
                .onFailure { _error.value = "搜尋失敗：${it.message}" }
            _busy.value = false
        }
    }

    fun searchByImage(bytes: ByteArray, query: String?) {
        viewModelScope.launch {
            _busy.value = true
            _error.value = null
            runCatching {
                val part = MultipartBody.Part.createFormData(
                    "file",
                    "query.jpg",
                    bytes.toRequestBody("image/jpeg".toMediaType()),
                )
                val qBody = query?.takeIf { it.isNotBlank() }?.toRequestBody("text/plain".toMediaType())
                api.searchImage(file = part, query = qBody)
            }
                .onSuccess { _state.value = it }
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
    vm: SearchViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val state by vm.state.collectAsState()
    val categories by vm.categories.collectAsState()
    val colors by vm.colors.collectAsState()
    val busy by vm.busy.collectAsState()
    val error by vm.error.collectAsState()

    var query by remember { mutableStateOf("") }
    var selectedCat by remember { mutableStateOf<String?>(null) }
    var selectedColor by remember { mutableStateOf<String?>(null) }
    var showSheet by remember { mutableStateOf(false) }
    var showOther by remember { mutableStateOf(false) }

    var pendingCameraFile by remember { mutableStateOf<File?>(null) }
    var pendingCameraUri by remember { mutableStateOf<Uri?>(null) }

    val imagePicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri: Uri? ->
        if (uri == null) return@rememberLauncherForActivityResult
        val bytes = ctx.contentResolver.openInputStream(uri)?.use { it.readBytes() } ?: return@rememberLauncherForActivityResult
        vm.searchByImage(bytes, query)
    }

    val takePictureLauncher = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture()) { ok ->
        val file = pendingCameraFile
        if (ok && file != null && file.isFile) {
            vm.searchByImage(file.readBytes(), query)
        }
    }

    fun launchCameraSearch() {
        val dir = File(ctx.cacheDir, "search").apply { mkdirs() }
        val f = File(dir, "search_query.jpg")
        val uri = FileProvider.getUriForFile(ctx, "${ctx.packageName}.fileprovider", f)
        pendingCameraFile = f
        pendingCameraUri = uri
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

    if (showSheet) {
        val q = state?.next_question
        ModalBottomSheet(onDismissRequest = { showSheet = false }) {
            Column(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 20.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text(
                        "進一步縮小範圍（剩 ${state?.items?.size ?: 0} 件主要符合）",
                        style = MaterialTheme.typography.titleMedium,
                        color = MaterialTheme.colorScheme.primary,
                    )
                    if (state?.can_back == true) {
                        TextButton(onClick = { vm.stepBack() }, enabled = !busy) {
                            Text("返回上一題")
                        }
                    }
                }

                if (q == null) {
                    Text("目前有 ${state?.items?.size ?: 0} 件主要候選物品。點擊照片查看物品資訊。")
                    Button(onClick = { showSheet = false }, modifier = Modifier.fillMaxWidth()) { Text("查看結果") }
                } else {
                    if (state?.query_features.orEmpty().isNotEmpty()) {
                        Text(
                            "先依你輸入的線索比對：${state?.query_features.orEmpty().joinToString("、")}",
                            style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
                    Text(q.question, style = MaterialTheme.typography.titleLarge)
                    Text(
                        "以下是候選物品中最能縮小範圍的特徵，請選擇符合的一項；不確定也可以略過。",
                        style = MaterialTheme.typography.bodyMedium,
                    )
                    FlowRow(
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        q.options.forEach { opt ->
                            val isSkip = opt == "不確定"
                            if (isSkip) {
                                OutlinedButton(onClick = { vm.answerQuestion(q.attribute, opt) }, enabled = !busy) {
                                    Text(opt)
                                }
                            } else {
                                FilledTonalButton(onClick = { vm.answerQuestion(q.attribute, opt) }, enabled = !busy) {
                                    Text(opt)
                                }
                            }
                        }
                    }
                }
                Spacer(Modifier.height(16.dp))
            }
        }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("失物招領搜尋") },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                },
                actions = {
                    IconButton(onClick = {
                        if (ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED) {
                            launchCameraSearch()
                        } else {
                            camPermLauncher.launch(Manifest.permission.CAMERA)
                        }
                    }) {
                        Icon(Icons.Default.PhotoCamera, contentDescription = "拍照搜圖")
                    }
                    IconButton(onClick = { imagePicker.launch("image/*") }) {
                        Icon(Icons.Default.ImageSearch, contentDescription = "從相簿選圖")
                    }
                },
            )
        },
        floatingActionButton = {
            if (state?.next_question != null) {
                ExtendedFloatingActionButton(
                    onClick = { showSheet = true },
                    icon = { Icon(Icons.Default.QuestionAnswer, contentDescription = null) },
                    text = { Text("縮小範圍 (${state?.items?.size ?: 0})") },
                )
            }
        },
    ) { pad ->
        Column(modifier = Modifier.padding(pad).fillMaxSize()) {
            // Search input + action row
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                OutlinedTextField(
                    value = query,
                    onValueChange = { query = it },
                    placeholder = { Text("輸入物品名稱、品牌、顏色或特徵...") },
                    singleLine = true,
                    modifier = Modifier.weight(1f),
                )
                Button(
                    onClick = { vm.search(query, selectedCat, selectedColor) },
                    enabled = !busy,
                    modifier = Modifier.height(54.dp),
                ) {
                    Icon(Icons.Default.Search, contentDescription = "搜尋")
                }
            }

            // Category + color filter chips
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .horizontalScroll(rememberScrollState())
                    .padding(horizontal = 14.dp, vertical = 4.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Icon(Icons.Default.FilterList, contentDescription = null, modifier = Modifier.align(Alignment.CenterVertically))
                categories.forEach { cat ->
                    FilterChip(
                        selected = selectedCat == cat,
                        onClick = {
                            selectedCat = if (selectedCat == cat) null else cat
                            vm.search(query, selectedCat, selectedColor)
                        },
                        label = { Text(cat) },
                    )
                }
                colors.take(8).forEach { col ->
                    FilterChip(
                        selected = selectedColor == col,
                        onClick = {
                            selectedColor = if (selectedColor == col) null else col
                            vm.search(query, selectedCat, selectedColor)
                        },
                        label = { Text(col) },
                    )
                }
            }

            val queryFeatures = state?.query_features.orEmpty()
            if (queryFeatures.isNotEmpty()) {
                Column(
                    modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 4.dp),
                    verticalArrangement = Arrangement.spacedBy(4.dp),
                ) {
                    Text(
                        if (state?.extracted_keywords.orEmpty().isNotEmpty()) "本地 AI 已從圖片擷取關鍵字" else "已從關鍵字辨識的線索",
                        style = MaterialTheme.typography.labelMedium,
                    )
                    FlowRow(horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        queryFeatures.forEach { feature ->
                            AssistChip(onClick = {}, label = { Text(feature) })
                        }
                    }
                }
            }

            if (busy) LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
            if (error != null) {
                Text(error.orEmpty(), color = MaterialTheme.colorScheme.error, modifier = Modifier.padding(12.dp))
            }

            val items = state?.items.orEmpty()
            val others = state?.other_possible.orEmpty()

            LazyVerticalGrid(
                columns = GridCells.Fixed(2),
                contentPadding = PaddingValues(14.dp),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
                modifier = Modifier.fillMaxSize(),
            ) {
                items(items, key = { it.id }) { item ->
                    SearchItemCard(item = item, onClick = { onOpenItem(item.id) })
                }

                if (others.isNotEmpty()) {
                    item(span = { GridItemSpan(2) }) {
                        Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            TextButton(onClick = { showOther = !showOther }) {
                                Text(if (showOther) "收合其他可能（${others.size} 件）" else "展開其他可能（${others.size} 件）")
                            }
                        }
                    }
                    if (showOther) {
                        items(others, key = { "other_${it.id}" }) { item ->
                            SearchItemCard(item = item, onClick = { onOpenItem(item.id) })
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun SearchItemCard(item: ItemDto, onClick: () -> Unit) {
    ElevatedCard(
        modifier = Modifier.fillMaxWidth().clickable(onClick = onClick),
        shape = RoundedCornerShape(16.dp),
    ) {
        Column {
            Box(modifier = Modifier.fillMaxWidth().height(152.dp).background(Color(0xFFF1F5F9))) {
                AsyncImage(
                    model = "${PLACEHOLDER_BASE_URL}api/items/${item.id}/files/thumb.jpg",
                    contentDescription = item.subcategory ?: item.category,
                    contentScale = ContentScale.Crop,
                    modifier = Modifier.fillMaxSize(),
                )
                if (item.similarity != null) {
                    Surface(
                        color = MaterialTheme.colorScheme.primary.copy(alpha = 0.9f),
                        shape = RoundedCornerShape(8.dp),
                        modifier = Modifier.align(Alignment.TopEnd).padding(8.dp),
                    ) {
                        Text(
                            "${(item.similarity * 100).toInt()}%",
                            color = Color.White,
                            style = MaterialTheme.typography.labelMedium,
                            modifier = Modifier.padding(horizontal = 6.dp, vertical = 2.dp),
                        )
                    }
                }
            }
            Column(modifier = Modifier.padding(10.dp), verticalArrangement = Arrangement.spacedBy(3.dp)) {
                Text(
                    item.subcategory ?: item.category ?: "待認領失物",
                    style = MaterialTheme.typography.titleMedium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Text(
                    item.colors.joinToString(" / ").ifBlank { item.material ?: "" },
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1,
                )
                if (item.location_name.isNotBlank()) {
                    Text(
                        item.location_name,
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.primary,
                        maxLines = 1,
                    )
                }
            }
        }
    }
}
