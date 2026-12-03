package tw.lostfound.shiguang.ui.detail

import android.content.Context
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Pause
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.VerifiedUser
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import coil.compose.AsyncImage
import dagger.hilt.android.lifecycle.HiltViewModel
import io.github.sceneview.Scene
import io.github.sceneview.math.Position
import io.github.sceneview.math.Rotation
import io.github.sceneview.node.ModelNode
import io.github.sceneview.rememberCameraManipulator
import io.github.sceneview.rememberCameraNode
import io.github.sceneview.rememberEngine
import io.github.sceneview.rememberModelLoader
import io.github.sceneview.rememberNodes
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.PLACEHOLDER_BASE_URL
import tw.lostfound.shiguang.core.network.dto.ItemDto
import java.io.File
import javax.inject.Inject
import kotlin.math.sin

@HiltViewModel
class ItemDetailViewModel @Inject constructor(
    private val api: ApiService,
    private val okHttp: OkHttpClient,
) : ViewModel() {

    private val _item = MutableStateFlow<ItemDto?>(null)
    val item = _item.asStateFlow()

    private val _glbFile = MutableStateFlow<File?>(null)
    val glbFile = _glbFile.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    fun load(itemId: String, context: Context) {
        viewModelScope.launch {
            _error.value = null
            runCatching { api.getItem(itemId) }
                .onSuccess { dto ->
                    _item.value = dto
                    if (dto.render_mode == "mesh") {
                        downloadGlb(itemId, context)
                    }
                }
                .onFailure { _error.value = "載入失敗：${it.message}" }
        }
    }

    private suspend fun downloadGlb(itemId: String, context: Context) {
        runCatching {
            val dst = withContext(Dispatchers.IO) {
                val dir = File(context.cacheDir, "models").apply { mkdirs() }
                val file = File(dir, "$itemId.glb")
                if (file.isFile && file.length() > 1024L) return@withContext file
                val req = Request.Builder().url("${PLACEHOLDER_BASE_URL}api/items/$itemId/files/model.glb").build()
                okHttp.newCall(req).execute().use { resp ->
                    if (!resp.isSuccessful) error("GLB 下載失敗：${resp.code}")
                    resp.body!!.byteStream().use { inp ->
                        file.outputStream().use { out -> inp.copyTo(out) }
                    }
                }
                file
            }
            _glbFile.value = dst
        }.onFailure {
            _error.value = "3D 模型載入失敗，已切換照片旋轉檢視"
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
    val ctx = LocalContext.current
    val item by vm.item.collectAsState()
    val glbFile by vm.glbFile.collectAsState()
    val error by vm.error.collectAsState()

    var autoRotate by remember { mutableStateOf(true) }
    var resetTick by remember { mutableIntStateOf(0) }

    LaunchedEffect(itemId) { vm.load(itemId, ctx) }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(item?.subcategory ?: item?.category ?: "3D 物品詳情") },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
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
            // Interactive Floating 3D GLB Viewer / 360 Photo Fallback
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .height(350.dp)
                    .background(
                        Brush.verticalGradient(
                            listOf(Color(0xFFE2E8F0), Color(0xFFF8FAFC))
                        )
                    ),
            ) {
                val modelFile = glbFile
                if (item?.render_mode == "mesh" && modelFile != null) {
                    Floating3DModelStage(
                        glbFile = modelFile,
                        autoRotate = autoRotate,
                        resetTick = resetTick,
                    )
                } else {
                    AsyncImage(
                        model = "${PLACEHOLDER_BASE_URL}api/items/$itemId/files/photo_spin.webp",
                        contentDescription = "360° 實拍旋轉預覽",
                        contentScale = ContentScale.Fit,
                        modifier = Modifier.fillMaxSize(),
                    )
                }

                // Controls overlay
                Row(
                    modifier = Modifier.align(Alignment.BottomEnd).padding(12.dp),
                    horizontalArrangement = Arrangement.spacedBy(8.dp),
                ) {
                    FilledTonalIconButton(onClick = { autoRotate = !autoRotate }) {
                        Icon(if (autoRotate) Icons.Default.Pause else Icons.Default.PlayArrow, contentDescription = "旋轉切換")
                    }
                    FilledTonalIconButton(onClick = { resetTick++ }) {
                        Icon(Icons.Default.Refresh, contentDescription = "重置視角")
                    }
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
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            itDto.tags.forEach { tg -> SuggestionChip(onClick = {}, label = { Text("#$tg") }) }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun Floating3DModelStage(
    glbFile: File,
    autoRotate: Boolean,
    resetTick: Int,
) {
    val engine = rememberEngine()
    val modelLoader = rememberModelLoader(engine)
    val cameraNode = rememberCameraNode(engine) {
        position = Position(x = 0f, y = 0.28f, z = 2.15f)
    }
    val childNodes = rememberNodes()
    val modelNodeState = remember { mutableStateOf<ModelNode?>(null) }

    LaunchedEffect(glbFile.absolutePath, resetTick) {
        val instance = modelLoader.createModelInstance(glbFile)
        val node = ModelNode(
            modelInstance = instance,
            scaleToUnits = 1.15f,
            centerOrigin = Position(0f, 0f, 0f),
        )
        childNodes.clear()
        childNodes += node
        modelNodeState.value = node
        cameraNode.position = Position(x = 0f, y = 0.28f, z = 2.15f)
        cameraNode.lookAt(Position(0f, 0.05f, 0f))
    }

    var startNs by remember { mutableLongStateOf(0L) }

    Box(modifier = Modifier.fillMaxSize()) {
        // Soft ground shadow oval beneath floating 3D object
        Canvas(modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 36.dp).size(180.dp, 36.dp)) {
            drawOval(
                brush = Brush.radialGradient(
                    listOf(Color.Black.copy(alpha = 0.22f), Color.Transparent)
                )
            )
        }

        Scene(
            modifier = Modifier.fillMaxSize(),
            engine = engine,
            modelLoader = modelLoader,
            cameraNode = cameraNode,
            cameraManipulator = rememberCameraManipulator(
                orbitHomePosition = Position(0f, 0.28f, 2.15f),
                targetPosition = Position(0f, 0.05f, 0f),
            ),
            childNodes = childNodes,
            onFrame = { frameTimeNanos ->
                if (startNs == 0L) startNs = frameTimeNanos
                val sec = (frameTimeNanos - startNs) / 1_000_000_000f
                modelNodeState.value?.let { node ->
                    val bobY = 0.08f + sin(sec * 2.1f) * 0.045f
                    node.position = Position(x = 0f, y = bobY, z = 0f)
                    if (autoRotate) {
                        node.rotation = Rotation(x = 0f, y = (sec * 28f) % 360f, z = 0f)
                    }
                }
            },
        )
    }
}

@Composable
private fun DetailRow(label: String, value: String) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
        Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant, style = MaterialTheme.typography.bodyMedium)
        Text(value, fontWeight = FontWeight.Medium, style = MaterialTheme.typography.bodyMedium)
    }
}
