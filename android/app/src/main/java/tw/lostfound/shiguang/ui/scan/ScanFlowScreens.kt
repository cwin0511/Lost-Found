package tw.lostfound.shiguang.ui.scan

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.hardware.camera2.CaptureRequest
import android.os.Handler
import android.os.Looper
import android.os.VibrationEffect
import android.os.Vibrator
import android.os.VibratorManager
import android.util.Range
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.camera2.interop.Camera2Interop
import androidx.camera.camera2.interop.ExperimentalCamera2Interop
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageCapture
import androidx.camera.core.ImageCaptureException
import androidx.camera.core.ImageProxy
import androidx.camera.core.Preview
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.exifinterface.media.ExifInterface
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
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicInteger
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

    private var pollJob: kotlinx.coroutines.Job? = null

    fun pollItemStatus(itemId: String) {
        pollJob?.cancel()
        pollJob = viewModelScope.launch {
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

    fun clearItemStatus() {
        pollJob?.cancel()
        _itemStatus.value = null
        _error.value = null
    }

    fun beginRetake(itemId: String, onReady: (String, List<Pair<Float, Float>>) -> Unit) {
        viewModelScope.launch {
            _error.value = null
            runCatching { api.startRetake(itemId) }
                .onSuccess { resp ->
                    draftStore.resetNewScan(UUID.randomUUID().toString())
                    draftStore.retakeItemId = itemId
                    draftStore.retakeSession = resp.session
                    draftStore.retakeGuides = resp.retake_guides
                    draftStore.retakeFoundAt = resp.found_at
                    draftStore.retakeLocationId = resp.location_id
                    draftStore.retakeStorageSlot = resp.storage_slot
                    draftStore.retakeNotes = resp.notes
                    val targets = resp.retake_guides.map {
                        ((it.azimuth_deg ?: 0.0).toFloat()) to ((it.elevation_deg ?: 20.0).toFloat())
                    }
                    draftStore.retakeTargets = targets
                    onReady(resp.session, targets)
                }
                .onFailure { _error.value = "啟動補拍失敗：${it.message}" }
        }
    }

    fun publishAsPhotoMode(itemId: String) {
        viewModelScope.launch {
            _error.value = null
            runCatching { api.publishPhotoMode(itemId) }
                .onSuccess {
                    _itemStatus.value = null
                    pollItemStatus(itemId)
                }
                .onFailure { _error.value = "切換照片模式失敗：${it.message}" }
        }
    }
}

private class LivePoseState {
    @Volatile var az: Float = 0f
    @Volatile var el: Float = 15f
    @Volatile var angularVel: Float = 0f
    @Volatile var scanning: Boolean = false
    @Volatile var showFlip: Boolean = false
    @Volatile var phase: CapturePhase = CapturePhase.UPRIGHT
}

@OptIn(ExperimentalMaterial3Api::class)
@androidx.annotation.OptIn(ExperimentalCamera2Interop::class)
@Composable
fun CaptureScreen(
    retakeMode: Boolean = false,
    onBack: () -> Unit,
    onFinishedCapture: () -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val mainHandler = remember { Handler(Looper.getMainLooper()) }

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
            targetSectors = vm.draftStore.retakeTargets,
        )
    }
    val fastSelector = remember { FastScanSelector() }
    val livePose = remember { LivePoseState() }
    val seqA = remember { AtomicInteger(0) }
    val seqB = remember { AtomicInteger(0) }
    val phaseCompleting = remember { AtomicBoolean(false) }

    var currentPhase by remember {
        mutableStateOf(if (retakeMode) CapturePhase.RETAKE else CapturePhase.UPRIGHT)
    }
    var isScanning by remember { mutableStateOf(retakeMode) }
    var elapsedSec by remember { mutableIntStateOf(0) }
    var showFlipDialog by remember { mutableStateOf(false) }
    var azimuthDeg by remember { mutableFloatStateOf(0f) }
    var elevationDeg by remember { mutableFloatStateOf(15f) }
    var angularVel by remember { mutableFloatStateOf(0f) }
    var sharpness by remember { mutableDoubleStateOf(100.0) }
    var brightness by remember { mutableDoubleStateOf(128.0) }
    var capturedCount by remember { mutableIntStateOf(0) }
    var phaseProgressTick by remember { mutableIntStateOf(0) }

    LaunchedEffect(isScanning, showFlipDialog, retakeMode) {
        if (retakeMode || !isScanning || showFlipDialog) return@LaunchedEffect
        while (true) {
            delay(1000L)
            elapsedSec++
        }
    }

    // GameRotationVector (preferred, no magnetometer jitter) + RotationVector fallback + Gyroscope
    DisposableEffect(Unit) {
        val sm = ctx.getSystemService(Context.SENSOR_SERVICE) as SensorManager
        val rotSensor = sm.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR)
            ?: sm.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
        val gyroSensor = sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
        val rotMat = FloatArray(9)
        val ori = FloatArray(3)
        val listener = object : SensorEventListener {
            override fun onSensorChanged(event: SensorEvent) {
                if (event.sensor.type == Sensor.TYPE_GAME_ROTATION_VECTOR ||
                    event.sensor.type == Sensor.TYPE_ROTATION_VECTOR
                ) {
                    SensorManager.getRotationMatrixFromVector(rotMat, event.values)
                    SensorManager.getOrientation(rotMat, ori)
                    val az = (ori[0] * 180f / PI.toFloat())
                    val pitchDeg = (ori[1] * 180f / PI.toFloat())
                    val el = (90f + pitchDeg).coerceIn(-15f, 89f)
                    azimuthDeg = az
                    elevationDeg = el
                    livePose.az = az
                    livePose.el = el
                } else if (event.sensor.type == Sensor.TYPE_GYROSCOPE) {
                    val wx = event.values[0]
                    val wy = event.values[1]
                    val wz = event.values[2]
                    val vel = kotlin.math.sqrt(wx * wx + wy * wy + wz * wz)
                    angularVel = vel
                    livePose.angularVel = vel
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

    fun triggerVibration(doublePulse: Boolean = false) {
        runCatching {
            val vib = if (android.os.Build.VERSION.SDK_INT >= 31) {
                (ctx.getSystemService(Context.VIBRATOR_MANAGER_SERVICE) as VibratorManager).defaultVibrator
            } else {
                @Suppress("DEPRECATION")
                ctx.getSystemService(Context.VIBRATOR_SERVICE) as Vibrator
            }
            if (doublePulse) {
                vib.vibrate(VibrationEffect.createWaveform(longArrayOf(0, 60, 80, 90), -1))
            } else {
                vib.vibrate(VibrationEffect.createOneShot(32, VibrationEffect.DEFAULT_AMPLITUDE))
            }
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

    // Auto shutter loop ONLY in retake mode
    LaunchedEffect(retakeMode, azimuthDeg, elevationDeg, sharpness, brightness, currentPhase, showFlipDialog) {
        if (!retakeMode || !hasCamPerm || showFlipDialog) return@LaunchedEffect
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

    val (donePhase, totalPhase) = remember(phaseProgressTick, currentPhase, retakeMode) {
        if (retakeMode) tracker.phaseProgress(currentPhase)
        else fastSelector.progress(currentPhase)
    }

    if (showFlipDialog) {
        AlertDialog(
            onDismissRequest = {},
            icon = { Icon(Icons.Default.FlipCameraAndroid, contentDescription = null) },
            title = { Text("請將物品翻面") },
            text = {
                Text(
                    if (retakeMode) {
                        "第一階段（正放全角度）已完成！為了確保底部與側面完整重建（達 90% 門檻），請將物品翻轉另一面平放桌面後，繼續補拍 10° 與 35° 兩圈。"
                    } else {
                        "第一階段完成！請將物品翻面放回中央，再轉一圈（用手轉動或轉盤皆可，約 10 秒）。"
                    }
                )
            },
            confirmButton = {
                Button(onClick = {
                    showFlipDialog = false
                    livePose.showFlip = false
                    phaseCompleting.set(false)
                    currentPhase = CapturePhase.FLIPPED
                    livePose.phase = CapturePhase.FLIPPED
                    if (!retakeMode) {
                        fastSelector.beginPhase(CapturePhase.FLIPPED, azimuthDeg)
                        phaseProgressTick++
                    }
                }) { Text("已翻面，開始第二階段") }
            },
        )
    }

    val topBarTitle = when {
        retakeMode -> "補拍遺漏角度 (${vm.draftStore.retakeSession})"
        currentPhase == CapturePhase.UPRIGHT -> "快速掃描 1/2：正放轉一圈"
        else -> "快速掃描 2/2：翻面轉一圈"
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(topBarTitle) },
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
                                    val ab = ImageAnalysis.Builder()
                                        .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                                    if (!retakeMode) {
                                        val resSelector = ResolutionSelector.Builder()
                                            .setAspectRatioStrategy(AspectRatioStrategy.RATIO_4_3_FALLBACK_AUTO_STRATEGY)
                                            .setResolutionStrategy(
                                                ResolutionStrategy(
                                                    android.util.Size(1920, 1440),
                                                    ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER,
                                                )
                                            )
                                            .build()
                                        ab.setResolutionSelector(resSelector)
                                            .setOutputImageFormat(ImageAnalysis.OUTPUT_IMAGE_FORMAT_YUV_420_888)
                                        Camera2Interop.Extender(ab)
                                            .setCaptureRequestOption(
                                                CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE,
                                                Range(30, 30),
                                            )
                                    }
                                    val analyzer = ab.build().apply {
                                        setAnalyzer(executor) { proxy ->
                                            try {
                                                val (s, b, roi) = computeLumaStatsAndRoi(proxy)
                                                if (!retakeMode && livePose.scanning && !livePose.showFlip) {
                                                    val ph = livePose.phase
                                                    val az = livePose.az
                                                    val el = livePose.el
                                                    val vel = livePose.angularVel
                                                    val nowMs = System.currentTimeMillis()
                                                    if (fastSelector.shouldCapture(ph, az, el, s, b, vel, roi, nowMs)) {
                                                        val sess = ph.sessionCode
                                                        val seq = if (ph == CapturePhase.UPRIGHT) seqA.getAndIncrement() else seqB.getAndIncrement()
                                                        val dir = File(ctx.filesDir, "scans/${vm.draftStore.draftId}").apply { mkdirs() }
                                                        val outFile = File(dir, "${sess}_${seq.toString().padStart(3, '0')}.jpg")
                                                        if (proxy.writeJpeg(outFile, quality = 92)) {
                                                            val frame = LocalCapturedFrame(seq, sess, outFile.absolutePath, az, el, null)
                                                            fastSelector.commit(ph, frame, roi, nowMs)
                                                            val totalNow = fastSelector.totalFramesFor(CapturePhase.UPRIGHT) +
                                                                fastSelector.totalFramesFor(CapturePhase.FLIPPED)
                                                            val doneNow = fastSelector.isPhaseComplete(ph)
                                                            mainHandler.post {
                                                                sharpness = s
                                                                brightness = b
                                                                capturedCount = totalNow
                                                                phaseProgressTick++
                                                                if (doneNow && !phaseCompleting.getAndSet(true)) {
                                                                    if (ph == CapturePhase.UPRIGHT) {
                                                                        triggerVibration(doublePulse = true)
                                                                        livePose.showFlip = true
                                                                        showFlipDialog = true
                                                                    } else {
                                                                        triggerVibration(doublePulse = true)
                                                                        livePose.scanning = false
                                                                        vm.draftStore.frames = fastSelector.finalFrames().toMutableList()
                                                                        vm.draftStore.lastCaptureSeconds = elapsedSec
                                                                        onFinishedCapture()
                                                                    }
                                                                }
                                                            }
                                                            return@setAnalyzer
                                                        }
                                                    }
                                                }
                                                mainHandler.post {
                                                    sharpness = s
                                                    brightness = b
                                                }
                                            } finally {
                                                proxy.close()
                                            }
                                        }
                                    }
                                    provider.unbindAll()
                                    if (retakeMode) {
                                        provider.bindToLifecycle(
                                            lifecycleOwner,
                                            CameraSelector.DEFAULT_BACK_CAMERA,
                                            preview,
                                            imageCapture,
                                            analyzer,
                                        )
                                    } else {
                                        provider.bindToLifecycle(
                                            lifecycleOwner,
                                            CameraSelector.DEFAULT_BACK_CAMERA,
                                            preview,
                                            analyzer,
                                        )
                                    }
                                }, ContextCompat.getMainExecutor(c))
                            }
                        },
                    )

                    if (retakeMode) {
                        Column(
                            modifier = Modifier
                                .align(Alignment.TopCenter)
                                .padding(top = 12.dp, start = 16.dp, end = 16.dp),
                            horizontalAlignment = Alignment.CenterHorizontally,
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            CoverageDomeOverlay(
                                buckets = tracker.phaseBuckets(currentPhase),
                                azimuthDeg = azimuthDeg,
                                elevationDeg = elevationDeg,
                                modifier = Modifier.size(144.dp),
                            )
                            val guideLine = vm.draftStore.retakeGuides
                                .take(3)
                                .joinToString("、") { "${it.sector}(${it.elevation})" }
                            Surface(
                                color = Color(0xFFB45309).copy(alpha = 0.88f),
                                shape = RoundedCornerShape(10.dp),
                            ) {
                                Text(
                                    if (guideLine.isNotBlank()) {
                                        "待補：$guideLine — 將該面轉向鏡頭按拍攝或移動對準黃點"
                                    } else {
                                        "將缺少角度轉向鏡頭按「手動拍攝」，建議補拍 4–6 張"
                                    },
                                    color = Color.White,
                                    style = MaterialTheme.typography.labelMedium,
                                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                )
                            }
                        }
                    } else if (isScanning) {
                        val (done, target) = remember(phaseProgressTick, currentPhase) { fastSelector.progress(currentPhase) }
                        val speedState = fastSelector.speedState(angularVel)
                        FastScanOverlay(
                            done = done,
                            target = target,
                            elapsedSec = elapsedSec,
                            speedState = speedState,
                            modifier = Modifier
                                .align(Alignment.TopCenter)
                                .padding(top = 12.dp),
                        )
                        // Center reticle framing box
                        Canvas(modifier = Modifier.align(Alignment.Center).size(200.dp)) {
                            drawRect(
                                color = Color.White.copy(alpha = 0.45f),
                                style = Stroke(width = 3f),
                            )
                        }
                    }

                    Surface(
                        color = Color.Black.copy(alpha = 0.62f),
                        shape = RoundedCornerShape(14.dp),
                        modifier = Modifier.align(Alignment.BottomCenter).padding(12.dp),
                    ) {
                        Column(modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp), horizontalAlignment = Alignment.CenterHorizontally) {
                            Text(
                                if (retakeMode) {
                                    "格位 $donePhase / $totalPhase  •  已拍 $capturedCount 張  •  清晰度 ${sharpness.toInt()}"
                                } else {
                                    "本階段 $donePhase/$totalPhase  •  累計 $capturedCount 張  •  清晰度 ${sharpness.toInt()}"
                                },
                                color = Color.White,
                                style = MaterialTheme.typography.labelMedium,
                            )
                            Text(
                                "方位 ${azimuthDeg.toInt()}° | 仰角 ${elevationDeg.toInt()}° | ${if (vm.draftStore.arCoreSupported) "ARCore 就緒" else "支援轉物／繞拍"}",
                                color = Color(0xFFCCFBF1),
                                style = MaterialTheme.typography.labelMedium,
                            )
                        }
                    }
                }

                // Bottom controls
                if (!retakeMode && !isScanning) {
                    Column(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(MaterialTheme.colorScheme.surface)
                            .padding(16.dp),
                        verticalArrangement = Arrangement.spacedBy(10.dp),
                    ) {
                        Text(
                            "手機可固定不動（俯角約 30°–45° 對準物品），直接用手或轉盤將物品轉一圈 → 翻面再轉一圈；也可手持手機繞物品拍攝（約 20–30 秒完成）。",
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                        Button(
                            onClick = {
                                fastSelector.beginPhase(CapturePhase.UPRIGHT, azimuthDeg)
                                phaseCompleting.set(false)
                                currentPhase = CapturePhase.UPRIGHT
                                livePose.phase = CapturePhase.UPRIGHT
                                livePose.showFlip = false
                                livePose.scanning = true
                                isScanning = true
                                elapsedSec = 0
                                phaseProgressTick++
                            },
                            modifier = Modifier.fillMaxWidth().height(52.dp),
                        ) {
                            Icon(Icons.Default.PlayArrow, contentDescription = null)
                            Spacer(Modifier.width(8.dp))
                            Text("開始 30 秒快速掃描")
                        }
                    }
                } else {
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(MaterialTheme.colorScheme.surface)
                            .padding(16.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        if (retakeMode) {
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
                        } else {
                            Text(
                                "免按快門，均速轉動／繞行中…",
                                style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }

                        val canFinishPhase = if (retakeMode) {
                            capturedCount >= 4
                        } else {
                            fastSelector.totalFramesFor(currentPhase) >= 12
                        }

                        Button(
                            onClick = {
                                if (retakeMode) {
                                    onFinishedCapture()
                                } else if (currentPhase == CapturePhase.UPRIGHT) {
                                    livePose.showFlip = true
                                    showFlipDialog = true
                                } else {
                                    livePose.scanning = false
                                    vm.draftStore.frames = fastSelector.finalFrames().toMutableList()
                                    vm.draftStore.lastCaptureSeconds = elapsedSec
                                    onFinishedCapture()
                                }
                            },
                            enabled = canFinishPhase,
                        ) {
                            Icon(Icons.Default.CheckCircle, contentDescription = null)
                            Spacer(Modifier.width(6.dp))
                            Text(
                                when {
                                    retakeMode -> "完成預覽"
                                    currentPhase == CapturePhase.UPRIGHT -> "完成此階段"
                                    else -> "完成此階段"
                                }
                            )
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun FastScanOverlay(
    done: Int,
    target: Int,
    elapsedSec: Int,
    speedState: SpeedState,
    modifier: Modifier = Modifier,
) {
    val speedLabel = when (speedState) {
        SpeedState.OK -> "自動連拍中 ✓"
        SpeedState.WAITING_MOTION -> "請轉動物品（或移動手機）"
        SpeedState.TOO_FAST -> "轉太快／手部移動中，請放慢或鬆手"
    }
    val speedColor = when (speedState) {
        SpeedState.OK -> Color(0xFF16A34A)
        SpeedState.WAITING_MOTION -> Color(0xFFD97706)
        SpeedState.TOO_FAST -> Color(0xFFDC2626)
    }

    Column(
        modifier = modifier,
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Surface(
            color = Color.Black.copy(alpha = 0.65f),
            shape = RoundedCornerShape(20.dp),
        ) {
            Row(
                modifier = Modifier.padding(horizontal = 14.dp, vertical = 6.dp),
                horizontalArrangement = Arrangement.spacedBy(10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "%02d:%02d".format(elapsedSec / 60, elapsedSec % 60),
                    color = Color.White,
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                )
                Surface(color = speedColor, shape = RoundedCornerShape(10.dp)) {
                    Text(
                        speedLabel,
                        color = Color.White,
                        style = MaterialTheme.typography.labelMedium,
                        modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                    )
                }
            }
        }

        val sweep = (done.toFloat() / target.coerceAtLeast(1).toFloat()).coerceIn(0f, 1f) * 360f
        Box(modifier = Modifier.size(112.dp), contentAlignment = Alignment.Center) {
            Canvas(modifier = Modifier.fillMaxSize()) {
                val stroke = 12f
                drawCircle(color = Color.Black.copy(alpha = 0.45f))
                drawArc(
                    color = Color.White.copy(alpha = 0.25f),
                    startAngle = -90f,
                    sweepAngle = 360f,
                    useCenter = false,
                    style = Stroke(width = stroke),
                )
                drawArc(
                    color = Color(0xFF14B8A6),
                    startAngle = -90f,
                    sweepAngle = sweep,
                    useCenter = false,
                    style = Stroke(width = stroke),
                )
            }
            Text(
                "$done/$target",
                color = Color.White,
                style = MaterialTheme.typography.titleMedium,
                fontWeight = FontWeight.Bold,
            )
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
    onQuickSubmitRetake: (String) -> Unit = {},
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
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
            val secPrefix = if (vm.draftStore.lastCaptureSeconds > 0) "本次拍攝 ${vm.draftStore.lastCaptureSeconds} 秒 • " else ""
            Text(
                "${secPrefix}共拍攝 ${vm.draftStore.frames.size} 張照片（左右拖曳可檢視每個角度清晰度，不用等待伺服器建構模型即可先行確認）",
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

            if (vm.draftStore.retakeItemId != null) {
                Button(
                    onClick = {
                        val workId = vm.enqueueUploadAndSubmit(
                            context = ctx,
                            locationId = vm.draftStore.retakeLocationId ?: 1,
                            foundAtIso = vm.draftStore.retakeFoundAt ?: Instant.now().toString(),
                            storageSlot = vm.draftStore.retakeStorageSlot.orEmpty(),
                            notes = vm.draftStore.retakeNotes.orEmpty(),
                        )
                        onQuickSubmitRetake("pending:$workId")
                    },
                    modifier = Modifier.fillMaxWidth().height(50.dp),
                ) {
                    Text("直接送出補拍重建（保留原拾獲資料）", fontWeight = FontWeight.Bold)
                }
                OutlinedButton(
                    onClick = onContinueToForm,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Text("修改拾獲地點／備註後送出")
                }
            } else {
                Button(
                    onClick = onContinueToForm,
                    modifier = Modifier.fillMaxWidth().height(50.dp),
                ) {
                    Text("確認清晰，下一步填寫拾獲資料", fontWeight = FontWeight.Bold)
                }
            }
        }
    }
}

private fun findLocationPath(nodes: List<LocationNode>, targetId: Int?): Triple<LocationNode?, LocationNode?, LocationNode?> {
    if (targetId == null) return Triple(null, null, null)
    for (n1 in nodes) {
        if (n1.id == targetId) return Triple(n1, null, null)
        for (n2 in n1.children) {
            if (n2.id == targetId) return Triple(n1, n2, null)
            for (n3 in n2.children) {
                if (n3.id == targetId) return Triple(n1, n2, n3)
            }
        }
    }
    return Triple(null, null, null)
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
        if (l1 == null && locations.isNotEmpty()) {
            val (p1, p2, p3) = findLocationPath(locations, vm.draftStore.retakeLocationId)
            if (p1 != null) {
                l1 = p1; l2 = p2; l3 = p3
            } else {
                l1 = locations.first()
            }
        }
    }

    var storageSlot by remember { mutableStateOf(vm.draftStore.retakeStorageSlot.orEmpty()) }
    var notes by remember { mutableStateOf(vm.draftStore.retakeNotes.orEmpty()) }
    val foundIso = remember { vm.draftStore.retakeFoundAt ?: Instant.now().toString() }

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
                    onSubmitted("pending:$workId")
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
    val errorMsg by vm.error.collectAsState()

    LaunchedEffect(itemOrWorkKey) {
        vm.clearItemStatus()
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
            errorMsg?.let { err ->
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                    Text(err, color = MaterialTheme.colorScheme.onErrorContainer, modifier = Modifier.padding(12.dp))
                }
            }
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
                    Text(
                        "品質檢核未過（已補拍 ${st.retake_count} / 2 次），請依以下角度補拍提示補強：",
                        color = MaterialTheme.colorScheme.error,
                        fontWeight = FontWeight.Bold,
                    )
                    st.retake_guides.forEach { g ->
                        ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                            Column(modifier = Modifier.padding(12.dp)) {
                                Text("${g.sector} • ${g.elevation}（${g.reason}）", fontWeight = FontWeight.Bold)
                                Text(g.hint, style = MaterialTheme.typography.bodyMedium)
                            }
                        }
                    }
                    if (st.retake_count < 2) {
                        Button(
                            onClick = { vm.beginRetake(resolvedItemId) { _, _ -> onStartRetakeCapture() } },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("開啟引導補拍模式（剩餘 ${2 - st.retake_count} 次）") }
                    }
                    OutlinedButton(
                        onClick = { vm.publishAsPhotoMode(resolvedItemId) },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("免補拍，改用 360° 實拍照片上架") }
                }
            }
            OutlinedButton(onClick = onBackHome, modifier = Modifier.fillMaxWidth()) { Text("返回主頁（背景持續處理）") }
        }
    }
}

private fun computeLumaStatsAndRoi(proxy: ImageProxy): Triple<Double, Double, FloatArray> {
    val plane = proxy.planes.firstOrNull() ?: return Triple(80.0, 128.0, FloatArray(1024))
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

    val rawRoi = FloatArray(32 * 32)
    val x0 = (w * 0.225f).toInt()
    val y0 = (h * 0.225f).toInt()
    val rw = (w * 0.55f).coerceAtLeast(32f)
    val rh = (h * 0.55f).coerceAtLeast(32f)
    for (ry in 0 until 32) {
        val py = (y0 + (ry * rh / 32f)).toInt().coerceIn(0, h - 1)
        val rowOff = py * stride
        for (rx in 0 until 32) {
            val px = (x0 + (rx * rw / 32f)).toInt().coerceIn(0, w - 1)
            val idx = rowOff + px
            rawRoi[ry * 32 + rx] = if (idx < data.size) (data[idx].toInt() and 0xFF).toFloat() else 0f
        }
    }
    val normRoi = FastScanSelector.normalizePatch(rawRoi)

    if (cnt == 0) return Triple(80.0, 128.0, normRoi)
    val mean = lapSum / cnt
    val variance = (lapSq / cnt) - mean * mean
    return Triple(variance, sum / cnt, normRoi)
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

private fun ImageProxy.writeJpeg(out: File, quality: Int = 92): Boolean {
    return runCatching {
        val w = width
        val h = height
        val yPlane = planes[0]
        val uPlane = planes[1]
        val vPlane = planes[2]

        val nv21 = ByteArray(w * h + 2 * ((w + 1) / 2) * ((h + 1) / 2))
        val yBuf = yPlane.buffer
        val yRowStride = yPlane.rowStride
        var dstPos = 0
        for (row in 0 until h) {
            yBuf.position(row * yRowStride)
            yBuf.get(nv21, dstPos, w)
            dstPos += w
        }

        val chromaH = (h + 1) / 2
        val chromaW = (w + 1) / 2
        val uBuf = uPlane.buffer
        val vBuf = vPlane.buffer
        val uRowStride = uPlane.rowStride
        val vRowStride = vPlane.rowStride
        val uPixStride = uPlane.pixelStride
        val vPixStride = vPlane.pixelStride

        for (row in 0 until chromaH) {
            val uRowBase = row * uRowStride
            val vRowBase = row * vRowStride
            for (col in 0 until chromaW) {
                nv21[dstPos++] = vBuf.get(vRowBase + col * vPixStride)
                nv21[dstPos++] = uBuf.get(uRowBase + col * uPixStride)
            }
        }

        FileOutputStream(out).use { fos ->
            YuvImage(nv21, ImageFormat.NV21, w, h, null)
                .compressToJpeg(Rect(0, 0, w, h), quality, fos)
        }
        val exifOri = when (imageInfo.rotationDegrees) {
            90 -> ExifInterface.ORIENTATION_ROTATE_90
            180 -> ExifInterface.ORIENTATION_ROTATE_180
            270 -> ExifInterface.ORIENTATION_ROTATE_270
            else -> ExifInterface.ORIENTATION_NORMAL
        }
        if (exifOri != ExifInterface.ORIENTATION_NORMAL) {
            val exif = ExifInterface(out.absolutePath)
            exif.setAttribute(ExifInterface.TAG_ORIENTATION, exifOri.toString())
            exif.saveAttributes()
        }
        true
    }.getOrDefault(false)
}
