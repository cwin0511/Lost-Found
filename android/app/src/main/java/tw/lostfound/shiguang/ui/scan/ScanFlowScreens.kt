package tw.lostfound.shiguang.ui.scan

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Camera
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.FlipCameraAndroid
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalLifecycleOwner
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.hilt.navigation.compose.hiltViewModel
import androidx.lifecycle.ViewModel
import androidx.lifecycle.viewModelScope
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.WorkManager
import com.google.ar.core.ArCoreApk
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json
import tw.lostfound.shiguang.core.network.ApiService
import tw.lostfound.shiguang.core.network.dto.ItemStatusResponse
import tw.lostfound.shiguang.core.network.dto.LocationNode
import tw.lostfound.shiguang.worker.FrameUploadWorker
import java.io.File
import java.io.FileOutputStream
import java.time.Instant
import java.util.UUID
import java.util.concurrent.Executors
import javax.inject.Inject
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.asin
import kotlin.math.atan2

@HiltViewModel
class ScanViewModel @Inject constructor(
    val draftStore: ScanDraftStore,
    private val api: ApiService,
    private val json: Json,
) : ViewModel() {

    private val _locations = MutableStateFlow<List<LocationNode>>(emptyList())
    val locations = _locations.asStateFlow()

    private val _itemStatus = MutableStateFlow<ItemStatusResponse?>(null)
    val itemStatus = _itemStatus.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    fun loadLocations() {
        viewModelScope.launch {
            runCatching { api.getLocations() }
                .onSuccess { _locations.value = it.locations }
        }
    }

    fun startFreshScan() {
        draftStore.resetNewScan(UUID.randomUUID().toString())
    }

    fun enqueueUploadAndSubmit(
        context: Context,
        locationId: Int,
        foundAtIso: String,
        storageSlot: String,
        notes: String,
    ): String {
        val dir = File(context.filesDir, "scans/${draftStore.draftId}").apply { mkdirs() }
        val manifest = File(dir, "frames.json")
        manifest.writeText(json.encodeToString(draftStore.frames.toList()))

        val data = Data.Builder()
            .putString(FrameUploadWorker.KEY_MANIFEST_PATH, manifest.absolutePath)
            .putString(FrameUploadWorker.KEY_EXISTING_ITEM_ID, draftStore.retakeItemId ?: "")
            .putString(FrameUploadWorker.KEY_FOUND_AT, foundAtIso)
            .putInt(FrameUploadWorker.KEY_LOCATION_ID, locationId)
            .putString(FrameUploadWorker.KEY_STORAGE_SLOT, storageSlot)
            .putString(FrameUploadWorker.KEY_NOTES, notes)
            .build()

        val req = OneTimeWorkRequestBuilder<FrameUploadWorker>()
            .setInputData(data)
            .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
            .build()

        WorkManager.getInstance(context).enqueueUniqueWork(
            "upload_${draftStore.draftId}",
            ExistingWorkPolicy.KEEP,
            req,
        )
        return req.id.toString()
    }

    fun pollItemStatus(itemId: String) {
        viewModelScope.launch {
            while (true) {
                runCatching { api.getItemStatus(itemId) }
                    .onSuccess {
                        _itemStatus.value = it
                        if (it.item_status in setOf("available", "needs_retake", "failed", "returned")) {
                            return@launch
                        }
                    }
                    .onFailure { _error.value = it.message }
                delay(3000L)
            }
        }
    }

    fun beginRetake(itemId: String, onReady: (String, List<Pair<Float, Float>>) -> Unit) {
        viewModelScope.launch {
            runCatching { api.startRetake(itemId) }
                .onSuccess { resp ->
                    draftStore.resetNewScan(UUID.randomUUID().toString())
                    draftStore.retakeItemId = itemId
                    draftStore.retakeSession = resp.session
                    val targets = resp.retake_guides.map {
                        ((it.azimuth_deg ?: 0.0).toFloat()) to ((it.elevation_deg ?: 20.0).toFloat())
                    }
                    onReady(resp.session, targets)
                }
                .onFailure { _error.value = "啟動補拍失敗：${it.message}" }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun CaptureScreen(
    retakeMode: Boolean = false,
    onBack: () -> Unit,
    onFinishedCapture: () -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current

    var hasCamPerm by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(ctx, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
        )
    }
    val permLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        hasCamPerm = granted
    }
    LaunchedEffect(Unit) {
        if (!hasCamPerm) permLauncher.launch(Manifest.permission.CAMERA)
        if (!retakeMode) vm.startFreshScan()
        runCatching {
            val avail = ArCoreApk.getInstance().checkAvailability(ctx)
            vm.draftStore.arCoreSupported = avail.isSupported
        }
    }

    val tracker = remember(retakeMode) {
        SphericalCoverageTracker(
            retakeMode = retakeMode,
            retakeSession = vm.draftStore.retakeSession,
        )
    }

    var currentPhase by remember {
        mutableStateOf(if (retakeMode) CapturePhase.RETAKE else CapturePhase.UPRIGHT)
    }
    var showFlipDialog by remember { mutableStateOf(false) }
    var azimuthDeg by remember { mutableFloatStateOf(0f) }
    var elevationDeg by remember { mutableFloatStateOf(15f) }
    var angularVel by remember { mutableFloatStateOf(0f) }
    var sharpness by remember { mutableDoubleStateOf(100.0) }
    var brightness by remember { mutableDoubleStateOf(128.0) }
    var capturedCount by remember { mutableIntStateOf(0) }
    var phaseProgressTick by remember { mutableIntStateOf(0) }

    // Gyroscope + RotationVector listener
    DisposableEffect(Unit) {
        val sm = ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager
        val rotSensor = sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val gyroSensor = sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
        val rotMat = FloatArray(9)
        val ori = FloatArray(3)
        val listener = object : SensorEventListener {
            override fun onSensorChanged(event: SensorEvent) {
                if (event.sensor.type == Sensor.TYPE_ROTATION_VECTOR) {
                    SensorManager.getRotationMatrixFromVector(rotMat, event.values)
                    SensorManager.getOrientation(rotMat, ori)
                    azimuthDeg = (ori[0] * 180f / PI.toFloat())
                    val pitchDeg = (ori[1] * 180f / PI.toFloat())
                    elevationDeg = (90f + pitchDeg).coerceIn(-15f, 89f)
                } else if (event.sensor.type == Sensor.TYPE_GYROSCOPE) {
                    val wx = event.values[0]
                    val wy = event.values[1]
                    val wz = event.values[2]
                    angularVel = kotlin.math.sqrt(wx * wx + wy * wy + wz * wz)
                }
            }

            override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
        }
        rotSensor?.let { sm.registerListener(listener, it, SensorManager.SENSOR_DELAY_GAME) }
        gyroSensor?.let { sm.registerListener(listener, it, SensorManager.SENSOR_DELAY_GAME) }
        onDispose { sm.unregisterListener(listener) }
    }

    val imageCapture = remember {
        ImageCapture.Builder()
            .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
            .build()
    }
    val executor = remember { Executors.newSingleThreadExecutor() }

    fun triggerVibration() {
        runCatching {
            val vib = if (android.os.Build.VERSION.SDK_INT >= 31) {
                (ctx.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager).defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                ctx.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
            }
            vib.vibrate(VibrationEffect.createOneShot(32, VibrationEffect.DEFAULT_AMPLITUDE))
        }
    }

    fun takeFrame(bucket: RingBucket?) {
        val sess = if (currentPhase == CapturePhase.RETAKE) vm.draftStore.retakeSession else currentPhase.sessionCode
        val idx = vm.draftStore.frames.count { it.session == sess }
        val dir = File(ctx.filesDir, "scans/${vm.draftStore.draftId}").apply { mkdirs() }
        val outFile = File(dir, "${sess}_${idx.toString().padStart(3, '0')}.jpg")
        val now = System.currentTimeMillis()
        tracker.markCaptured(bucket, azimuthDeg, elevationDeg, now)
        phaseProgressTick++

        val outputOpts = ImageCapture.OutputFileOptions.Builder(outFile).build()
        imageCapture.takePicture(
            outputOpts,
            executor,
            object : ImageCapture.OnImageSavedCallback {
                override fun onImageSaved(outputFileResults: ImageCapture.OutputFileResults) {
                    downscaleJpegInPlace(outFile, maxEdge = 3000)
                    vm.draftStore.frames.add(
                        LocalCapturedFrame(
                            idx = idx,
                            session = sess,
                            filePath = outFile.absolutePath,
                            azimuthDeg = azimuthDeg,
                            elevationDeg = elevationDeg,
                            arPosition = null,
                        )
                    )
                    capturedCount = vm.draftStore.frames.size
                    triggerVibration()
                }

                override fun onError(exception: ImageCaptureException) = Unit
            },
        )
    }

    // Auto shutter loop when holding steady over an uncovered slot
    LaunchedEffect(azimuthDeg, elevationDeg, sharpness, brightness, currentPhase, showFlipDialog) {
        if (!hasCamPerm || showFlipDialog) return@LaunchedEffect
        val bucket = tracker.shouldAutoTrigger(
            phase = currentPhase,
            azDeg = azimuthDeg,
            elDeg = elevationDeg,
            sharpness = sharpness,
            brightness = brightness,
            angularVelRad = angularVel,
            nowMs = System.currentTimeMillis(),
        )
        if (bucket != null) {
            takeFrame(bucket)
        }
    }

    val (donePhase, totalPhase) = remember(phaseProgressTick, currentPhase) {
        tracker.phaseProgress(currentPhase)
    }

    if (showFlipDialog) {
        AlertDialog(
            onDismissRequest = {},
            icon = { Icon(Icons.Default.FlipCameraAndroid, contentDescription = null) },
            title = { Text("請將物品翻面") },
            text = { Text("第一階段（正放全角度）已完成！為了確保底部與側面完整重建（達 90% 門檻），請將物品翻轉另一面平放桌面後，繼續補拍 10° 與 35° 兩圈。") },
            confirmButton = {
                Button(onClick = {
                    showFlipDialog = false
                    currentPhase = CapturePhase.FLIPPED
                }) { Text("已翻面，開始第二階段") }
            },
        )
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(currentPhase.label) },
                navigationIcon = {
                    IconButton(onClick = onBack) { Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回") }
                },
            )
        },
    ) { pad ->
        Column(modifier = Modifier.padding(pad).fillMaxSize()) {
            if (!hasCamPerm) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    Button(onClick = { permLauncher.launch(Manifest.permission.CAMERA) }) {
                        Text("授予相機權限以開始 360° 掃描")
                    }
                }
            } else {
                Box(modifier = Modifier.weight(1f).fillMaxWidth()) {
                    AndroidView(
                        modifier = Modifier.fillMaxSize(),
                        factory = { c ->
                            PreviewView(c).also { pv ->
                                val providerFuture = ProcessCameraProvider.getInstance(c)
                                providerFuture.addListener({
                                    val provider = providerFuture.get()
                                    val preview = Preview.Builder().build().apply {
                                        surfaceProvider = pv.surfaceProvider
                                    }
                                    val analyzer = ImageAnalysis.Builder()
                                        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                                        .build()
                                        .apply {
                                            setAnalyzer(executor) { proxy ->
                                                val (s, b) = computeLumaStats(proxy)
                                                sharpness = s
                                                brightness = b
                                                proxy.close()
                                            }
                                        }
                                    provider.unbindAll()
                                    provider.bindToLifecycle(
                                        lifecycleOwner,
                                        CameraSelector.DEFAULT_BACK_CAMERA,
                                        preview,
                                        imageCapture,
                                        analyzer,
                                    )
                                }, ContextCompat.getMainExecutor(c))
                            }
                        },
                    )

                    // Spherical Ring Coverage HUD
                    CoverageDomeOverlay(
                        buckets = tracker.phaseBuckets(currentPhase),
                        azimuthDeg = azimuthDeg,
                        elevationDeg = elevationDeg,
                        modifier = Modifier
                            .align(Alignment.TopCenter)
                            .padding(top = 12.dp)
                            .size(164.dp),
                    )

                    Surface(
                        color = Color.Black.copy(alpha = 0.62f),
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier.align(Alignment.BottomCenter).padding(12.dp),
                    ) {
                        Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(
                                "格位 $donePhase / $totalPhase  •  已拍 $capturedCount 張  •  清晰度 ${sharpness.toInt()}",
                                color = Color.White,
                                style = MaterialTheme.typography.labelMedium,
                            )
                            Text(
                                "方位 ${azimuthDeg.toInt()}° | 仰角 ${elevationDeg.toInt()}° | ${if (vm.draftStore.arCoreSupported) "ARCore 就緒" else "CameraX+陀螺儀"}",
                                color = Color(0xFFCCFBF1),
                                style = MaterialTheme.typography.labelMedium,
                            )
                        }
                    }
                }

                // Bottom controls
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(MaterialTheme.colorScheme.surface)
                        .padding(16.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    FilledTonalButton(
                        onClick = {
                            val b = tracker.matchBucket(currentPhase, azimuthDeg, elevationDeg)
                            takeFrame(b)
                        },
                    ) {
                        Icon(Icons.Default.Camera, contentDescription = null)
                        Spacer(Modifier.width(6.dp))
                        Text("手動拍攝")
                    }

                    Button(
                        onClick = {
                            if (currentPhase == CapturePhase.UPRIGHT) {
                                tracker.fillRemainingForPhase(CapturePhase.UPRIGHT)
                                showFlipDialog = true
                            } else {
                                onFinishedCapture()
                            }
                        },
                        enabled = capturedCount >= if (retakeMode) 4 else 12,
                    ) {
                        Icon(Icons.Default.CheckCircle, contentDescription = null)
                        Spacer(Modifier.width(6.dp))
                        Text(if (currentPhase == CapturePhase.UPRIGHT) "進入翻面" else "完成預覽")
                    }
                }
            }
        }
    }
}

@Composable
private fun CoverageDomeOverlay(
    buckets: List<RingBucket>,
    azimuthDeg: Float,
    elevationDeg: Float,
    modifier: Modifier = Modifier,
) {
    Canvas(modifier = modifier) {
        val cx = size.width / 2f
        val cy = size.height / 2f
        val maxR = size.minDimension * 0.44f
        drawCircle(color = Color.Black.copy(alpha = 0.45f), radius = maxR + 10f)

        val ringRadii = mapOf(0 to maxR * 0.92f, 1 to maxR * 0.68f, 2 to maxR * 0.44f, 3 to maxR * 0.20f)
        buckets.forEach { b ->
            val r = ringRadii[b.ringIndex] ?: maxR * 0.7f
            val sweep = 360f / b.sectorCount.toFloat()
            val start = b.sectorIndex * sweep - 90f
            drawArc(
                color = if (b.captured) Color(0xFF14B8A6) else Color.White.copy(alpha = 0.35f),
                startAngle = start + 1.5f,
                sweepAngle = (sweep - 3f).coerceAtLeast(2f),
                useCenter = false,
                topLeft = Offset(cx - r, cy - r),
                size = Size(2 * r, 2 * r),
                style = Stroke(width = 11f),
            )
        }

        val normR = ((90f - elevationDeg.coerceIn(0f, 89f)) / 90f) * maxR
        val rad = (azimuthDeg - 90f) * (PI.toFloat() / 180f)
        val px = cx + normR * kotlin.math.cos(rad)
        val py = cy + normR * kotlin.math.sin(rad)
        drawCircle(color = Color(0xFFF59E0B), radius = 8f, center = Offset(px, py))
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InstantSpinPreviewScreen(
    onBackToRetake: () -> Unit,
    onContinueToForm: () -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val frames = remember { vm.draftStore.sortedFor360Spin() }
    var currentIdx by remember { mutableIntStateOf(0) }
    var autoSpin by remember { mutableStateOf(true) }

    LaunchedEffect(autoSpin, frames.size) {
        if (!autoSpin || frames.isEmpty()) return@LaunchedEffect
        while (true) {
            delay(110L)
            currentIdx = (currentIdx + 1) % frames.size
        }
    }

    val bmp: Bitmap? = remember(currentIdx, frames.size) {
        if (frames.isEmpty()) null else BitmapFactory.decodeFile(frames[currentIdx].filePath)
    }

    Scaffold(
        topBar = { TopAppBar(title = { Text("手機端即時 360° 照片預覽") }) },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                "共拍攝 ${vm.draftStore.frames.size} 張照片（左右拖曳可檢視每個角度清晰度，不用等待伺服器建構模型即可先行確認）",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            ElevatedCard(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .pointerInput(frames.size) {
                        if (frames.isEmpty()) return@pointerInput
                        detectHorizontalDragGestures { _, dragAmount ->
                            autoSpin = false
                            val step = if (dragAmount > 0) 1 else -1
                            currentIdx = ((currentIdx + step) + frames.size) % frames.size
                        }
                    },
            ) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    if (bmp != null) {
                        Image(
                            bitmap = bmp.asImageBitmap(),
                            contentDescription = "360° 預覽",
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else {
                        Text("尚無預覽照片")
                    }
                    Surface(
                        color = Color.Black.copy(alpha = 0.55f),
                        shape = RoundedCornerShape(10.dp),
                        modifier = Modifier.align(Alignment.BottomCenter).padding(12.dp),
                    ) {
                        Text(
                            "角度 ${currentIdx + 1}/${frames.size.coerceAtLeast(1)}（${frames.getOrNull(currentIdx)?.azimuthDeg?.toInt() ?: 0}°）",
                            color = Color.White,
                            modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp),
                        )
                    }
                }
            }

            Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                OutlinedButton(
                    onClick = { autoSpin = !autoSpin },
                    modifier = Modifier.weight(1f),
                ) {
                    Icon(Icons.Default.PlayArrow, contentDescription = null)
                    Text(if (autoSpin) "暫停旋轉" else "自動旋轉")
                }
                OutlinedButton(
                    onClick = onBackToRetake,
                    modifier = Modifier.weight(1f),
                ) {
                    Icon(Icons.Default.Refresh, contentDescription = null)
                    Text("重拍")
                }
            }

            Button(
                onClick = onContinueToForm,
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) {
                Text("確認清晰，下一步填寫拾獲資料", fontWeight = FontWeight.Bold)
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun InfoFormScreen(
    onSubmitted: (String) -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val locations by vm.locations.collectAsState()
    LaunchedEffect(Unit) { vm.loadLocations() }

    var l1 by remember { mutableStateOf<LocationNode?>(null) }
    var l2 by remember { mutableStateOf<LocationNode?>(null) }
    var l3 by remember { mutableStateOf<LocationNode?>(null) }
    LaunchedEffect(locations) {
        if (l1 == null && locations.isNotEmpty()) l1 = locations.first()
    }

    var storageSlot by remember { mutableStateOf("") }
    var notes by remember { mutableStateOf("") }
    val foundIso = remember { Instant.now().toString() }

    Scaffold(topBar = { TopAppBar(title = { Text("填寫拾獲時間與地點") }) }) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(14.dp),
        ) {
            Text("拾獲地點（三層選擇）", style = MaterialTheme.typography.titleMedium)
            FlowChipsRow(
                label = "第一層（建築／區域）",
                options = locations,
                selected = l1,
                nameOf = { it.name },
                onSelect = { l1 = it; l2 = it.children.firstOrNull(); l3 = null },
            )
            val l2List = l1?.children.orEmpty()
            if (l2List.isNotEmpty()) {
                FlowChipsRow("第二層（樓層）", l2List, l2, { it.name }) { l2 = it; l3 = it.children.firstOrNull() }
            }
            val l3List = l2?.children.orEmpty()
            if (l3List.isNotEmpty()) {
                FlowChipsRow("第三層（細部位置）", l3List, l3, { it.name }) { l3 = it }
            }

            OutlinedTextField(
                value = storageSlot,
                onValueChange = { storageSlot = it },
                label = { Text("櫃台保管櫃號（例：A-12）") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
            )
            OutlinedTextField(
                value = notes,
                onValueChange = { notes = it },
                label = { Text("管理員內部備註（不會公開給失主）") },
                minLines = 2,
                modifier = Modifier.fillMaxWidth(),
            )

            val selectedLocId = (l3 ?: l2 ?: l1)?.id ?: 1
            Button(
                onClick = {
                    val workId = vm.enqueueUploadAndSubmit(ctx, selectedLocId, foundIso, storageSlot, notes)
                    onSubmitted(vm.draftStore.retakeItemId ?: "pending:$workId")
                },
                modifier = Modifier.fillMaxWidth().height(50.dp),
            ) {
                Text("背景續傳並送出 3D 重建（${vm.draftStore.frames.size} 張）", fontWeight = FontWeight.Bold)
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun <T> FlowChipsRow(
    label: String,
    options: List<T>,
    selected: T?,
    nameOf: (T) -> String,
    onSelect: (T) -> Unit,
) {
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            options.forEach { item ->
                FilterChip(
                    selected = item == selected,
                    onClick = { onSelect(item) },
                    label = { Text(nameOf(item)) },
                )
            }
        }
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ProcessingAndRetakeScreen(
    itemOrWorkKey: String,
    onDoneAvailable: (String) -> Unit,
    onStartRetakeCapture: () -> Unit,
    onBackHome: () -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    var resolvedItemId by remember { mutableStateOf(if (itemOrWorkKey.startsWith("pending:")) "" else itemOrWorkKey) }
    val statusResp by vm.itemStatus.collectAsState()

    LaunchedEffect(itemOrWorkKey) {
        if (itemOrWorkKey.startsWith("pending:")) {
            val wid = UUID.fromString(itemOrWorkKey.removePrefix("pending:"))
            val wm = WorkManager.getInstance(ctx)
            while (true) {
                val info = wm.getWorkInfoById(wid).get()
                if (info?.state?.isFinished == true) {
                    val iid = info.outputData.getString(FrameUploadWorker.KEY_RESULT_ITEM_ID).orEmpty()
                    if (iid.isNotBlank()) {
                        resolvedItemId = iid
                        break
                    }
                }
                delay(1500L)
            }
        }
        if (resolvedItemId.isNotBlank()) vm.pollItemStatus(resolvedItemId)
    }

    Scaffold(topBar = { TopAppBar(title = { Text("3D 重建與品質驗證進度") }) }) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            if (resolvedItemId.isBlank()) {
                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                Text("正在透過 HTTPS 分段續傳照片至電腦伺服器...")
            } else {
                val st = statusResp
                val progress = (st?.job?.progress ?: 5) / 100f
                LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth())
                Text("物品編號：$resolvedItemId")
                Text("目前狀態：${st?.item_status ?: "processing"}（步驟：${st?.job?.step ?: "queued"} ${(progress * 100).toInt()}%）")

                if (st?.item_status == "available") {
                    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) {
                        Text(
                            "已通過 3D 相似度品質門檻（評分 ${st.quality_score ?: "OK"}），模型已上架！",
                            modifier = Modifier.padding(14.dp),
                        )
                    }
                    Button(onClick = { onDoneAvailable(resolvedItemId) }, modifier = Modifier.fillMaxWidth()) {
                        Text("查看 3D 物品詳情")
                    }
                } else if (st?.item_status == "needs_retake") {
                    Text("品質檢核未過，請依以下角度補拍提示補強：", color = MaterialTheme.colorScheme.error, fontWeight = FontWeight.Bold)
                    st.retake_guides.forEach { g ->
                        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                            Column(modifier = Modifier.padding(12.dp)) {
                                Text("${g.sector} • ${g.elevation}（${g.reason}）", fontWeight = FontWeight.Bold)
                                Text(g.hint, style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                    }
                    Button(
                        onClick = { vm.beginRetake(resolvedItemId) { _, _ -> onStartRetakeCapture() } },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("開啟引導補拍模式") }
                }
            }
            OutlinedButton(onClick = onBackHome, modifier = Modifier.fillMaxWidth()) { Text("返回主頁（背景持續處理）") }
        }
    }
}

private fun computeLumaStats(proxy: ImageProxy): Pair<Double, Double> {
    val plane = proxy.planes.firstOrNull() ?: return 80.0 to 128.0
    val buf = plane.buffer
    val w = proxy.width
    val h = proxy.height
    val stride = plane.rowStride
    val data = ByteArray(buf.remaining())
    buf.get(data)
    var sum = 0.0
    var lapSum = 0.0
    var lapSq = 0.0
    var cnt = 0
    val step = 6
    var y = step
    while (y < h - step) {
        var x = step
        while (x < w - step) {
            val idx = y * stride + x
            if (idx + stride < data.size && idx - stride >= 0) {
                val c = data[idx].toInt() and 0xFF
                val l = data[idx - 1].toInt() and 0xFF
                val r = data[idx + 1].toInt() and 0xFF
                val u = data[idx - stride].toInt() and 0xFF
                val d = data[idx + stride].toInt() and 0xFF
                val lap = (l + r + u + d - 4 * c).toDouble()
                sum += c
                lapSum += lap
                lapSq += lap * lap
                cnt++
            }
            x += step
        }
        y += step
    }
    if (cnt == 0) return 80.0 to 128.0
    val mean = lapSum / cnt
    val variance = (lapSq / cnt) - mean * mean
    return variance to (sum / cnt)
}

private fun downscaleJpegInPlace(file: File, maxEdge: Int = 3000) {
    runCatching {
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        BitmapFactory.decodeFile(file.absolutePath, opts)
        val curMax = maxOf(opts.outWidth, opts.outHeight)
        if (curMax <= maxEdge) return
        val ratio = curMax.toFloat() / maxEdge.toFloat()
        val bmp = BitmapFactory.decodeFile(file.absolutePath) ?: return
        val nw = (bmp.width / ratio).toInt().coerceAtLeast(1)
        val nh = (bmp.height / ratio).toInt().coerceAtLeast(1)
        val scaled = Bitmap.createScaledBitmap(bmp, nw, nh, true)
        FileOutputStream(file).use { out -> scaled.compress(Bitmap.CompressFormat.JPEG, 92, out) }
        if (scaled != bmp) scaled.recycle()
        bmp.recycle()
    }
}
