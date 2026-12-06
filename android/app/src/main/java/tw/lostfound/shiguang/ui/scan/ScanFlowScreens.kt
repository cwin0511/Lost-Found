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
import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectHorizontalDragGestures
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.Camera
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.Delete
import androidx.compose.material.icons.filled.FlipCameraAndroid
import androidx.compose.material.icons.filled.PlayArrow
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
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
import androidx.lifecycle.asFlow
import androidx.lifecycle.viewModelScope
import androidx.work.Data
import androidx.work.ExistingWorkPolicy
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.OutOfQuotaPolicy
import androidx.work.WorkInfo
import androidx.work.WorkManager
import com.google.ar.core.ArCoreApk
import dagger.hilt.android.lifecycle.HiltViewModel
import kotlinx.coroutines.delay
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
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

    private val _quickPreviewBitmap = MutableStateFlow<Bitmap?>(null)
    val quickPreviewBitmap = _quickPreviewBitmap.asStateFlow()

    private val _quickPreviewError = MutableStateFlow<String?>(null)
    val quickPreviewError = _quickPreviewError.asStateFlow()

    private val _error = MutableStateFlow<String?>(null)
    val error = _error.asStateFlow()

    private var quickPreviewItemId: String? = null
    private var quickPreviewLoadingItemId: String? = null
    private var quickPreviewJob: kotlinx.coroutines.Job? = null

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

        val request = PersistedUploadRequest(
            manifestPath = manifest.absolutePath,
            existingItemId = draftStore.retakeItemId.orEmpty(),
            foundAt = foundAtIso,
            locationId = locationId,
            storageSlot = storageSlot,
            notes = notes,
        )

        val req = OneTimeWorkRequestBuilder<FrameUploadWorker>()
            .setInputData(request.toWorkData())
            .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
            .build()

        persistUploadRequest(context, req.id, request)
        WorkManager.getInstance(context).enqueueUniqueWork(
            "upload_${draftStore.draftId}",
            ExistingWorkPolicy.KEEP,
            req,
        )
        return req.id.toString()
    }

    fun retryUpload(context: Context, previousWorkId: UUID): String {
        val previousFile = uploadRequestFile(context, previousWorkId)
        check(previousFile.isFile) { "找不到可重試的上傳資料，請返回後重新送出。" }
        val request = json.decodeFromString<PersistedUploadRequest>(previousFile.readText())
        val req = OneTimeWorkRequestBuilder<FrameUploadWorker>()
            .setInputData(request.toWorkData())
            .setExpedited(OutOfQuotaPolicy.RUN_AS_NON_EXPEDITED_WORK_REQUEST)
            .build()
        persistUploadRequest(context, req.id, request)
        WorkManager.getInstance(context).enqueue(req)
        previousFile.delete()
        return req.id.toString()
    }

    fun hasSavedUploadRequest(context: Context, workId: UUID): Boolean =
        uploadRequestFile(context, workId).isFile

    fun clearSavedUploadRequest(context: Context, workId: UUID) {
        uploadRequestFile(context, workId).delete()
    }

    private fun persistUploadRequest(context: Context, workId: UUID, request: PersistedUploadRequest) {
        val file = uploadRequestFile(context, workId)
        file.parentFile?.mkdirs()
        file.writeText(json.encodeToString(request))
    }

    private fun uploadRequestFile(context: Context, workId: UUID): File =
        File(context.filesDir, "scans/upload_requests/$workId.json")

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

    fun loadQuickPhotoPreview(itemId: String) {
        if (quickPreviewItemId == itemId || quickPreviewLoadingItemId == itemId) return
        quickPreviewJob?.cancel()
        quickPreviewItemId = null
        quickPreviewLoadingItemId = itemId
        _quickPreviewBitmap.value = null
        _quickPreviewError.value = null
        quickPreviewJob = viewModelScope.launch {
            try {
                val bitmap = withContext(Dispatchers.IO) {
                    api.getQuickPhotoPreview(itemId).use { body ->
                        val bytes = body.bytes()
                        BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                            ?: error("無法解碼快速照片預覽")
                    }
                }
                if (quickPreviewLoadingItemId == itemId) {
                    _quickPreviewBitmap.value = bitmap
                    quickPreviewItemId = itemId
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                if (quickPreviewLoadingItemId == itemId) {
                    _quickPreviewError.value = e.localizedMessage ?: "快速照片預覽載入失敗"
                }
            } finally {
                if (quickPreviewLoadingItemId == itemId) quickPreviewLoadingItemId = null
            }
        }
    }

    fun clearItemStatus() {
        pollJob?.cancel()
        quickPreviewJob?.cancel()
        quickPreviewItemId = null
        quickPreviewLoadingItemId = null
        _quickPreviewBitmap.value = null
        _quickPreviewError.value = null
        _itemStatus.value = null
        _error.value = null
    }

    fun beginRetake(itemId: String, onReady: (String) -> Unit) {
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
                    onReady(resp.session)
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

@kotlinx.serialization.Serializable
private data class PersistedUploadRequest(
    val manifestPath: String,
    val existingItemId: String,
    val foundAt: String,
    val locationId: Int,
    val storageSlot: String,
    val notes: String,
) {
    fun toWorkData(): Data = Data.Builder()
        .putString(FrameUploadWorker.KEY_MANIFEST_PATH, manifestPath)
        .putString(FrameUploadWorker.KEY_EXISTING_ITEM_ID, existingItemId)
        .putString(FrameUploadWorker.KEY_FOUND_AT, foundAt)
        .putInt(FrameUploadWorker.KEY_LOCATION_ID, locationId)
        .putString(FrameUploadWorker.KEY_STORAGE_SLOT, storageSlot)
        .putString(FrameUploadWorker.KEY_NOTES, notes)
        .build()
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
@Composable
fun PhotoCaptureScreen(
    retakeMode: Boolean = false,
    onBack: () -> Unit,
    onFinishedCapture: () -> Unit,
    vm: ScanViewModel = hiltViewModel(),
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val mainExecutor = remember(context) { ContextCompat.getMainExecutor(context) }
    val ioExecutor = remember { Executors.newSingleThreadExecutor() }
    val imageCapture = remember {
        ImageCapture.Builder()
            .setCaptureMode(ImageCapture.CAPTURE_MODE_MINIMIZE_LATENCY)
            .build()
    }
    val previewUseCase = remember { Preview.Builder().build() }
    val previewView = remember(context) {
        PreviewView(context).apply {
            scaleType = PreviewView.ScaleType.FIT_CENTER
            implementationMode = PreviewView.ImplementationMode.COMPATIBLE
        }
    }
    var hasCameraPermission by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED
        )
    }
    var cameraReady by remember { mutableStateOf(false) }
    var capturing by remember { mutableStateOf(false) }
    var captureError by remember { mutableStateOf<String?>(null) }
    val captureSession = if (retakeMode) vm.draftStore.retakeSession else "A"
    var capturedFrames by remember { mutableStateOf(emptyList<LocalCapturedFrame>()) }
    val sessionFrames = capturedFrames
        .filter { it.session == captureSession }
        .sortedBy { it.idx }

    val permissionLauncher = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        hasCameraPermission = granted
        if (!granted) captureError = "需要相機權限才能拍攝物品照片"
    }

    LaunchedEffect(Unit) {
        if (!retakeMode) vm.startFreshScan()
        if (!hasCameraPermission) permissionLauncher.launch(Manifest.permission.CAMERA)
    }

    DisposableEffect(hasCameraPermission, lifecycleOwner, previewView, imageCapture) {
        var boundProvider: ProcessCameraProvider? = null
        if (hasCameraPermission) {
            val providerFuture = ProcessCameraProvider.getInstance(context)
            providerFuture.addListener(
                {
                    try {
                        val provider = providerFuture.get()
                        previewUseCase.setSurfaceProvider(previewView.surfaceProvider)
                        provider.unbindAll()
                        provider.bindToLifecycle(
                            lifecycleOwner,
                            CameraSelector.DEFAULT_BACK_CAMERA,
                            previewUseCase,
                            imageCapture,
                        )
                        boundProvider = provider
                        cameraReady = true
                        captureError = null
                    } catch (exception: Exception) {
                        cameraReady = false
                        captureError = "相機啟動失敗：${exception.localizedMessage ?: "請重試"}"
                    }
                },
                mainExecutor,
            )
        } else {
            cameraReady = false
        }
        onDispose {
            cameraReady = false
            boundProvider?.unbind(previewUseCase, imageCapture)
        }
    }

    DisposableEffect(ioExecutor) {
        onDispose { ioExecutor.shutdown() }
    }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(if (retakeMode) "補拍物品照片" else "拍攝物品照片") },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                    }
                },
            )
        },
    ) { padding ->
        Column(
            modifier = Modifier.padding(padding).fillMaxSize().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Text(
                "至少拍 4 張、最多 6 張清晰照片。手機對準物品，慢慢轉動物品拍攝正面、背面與側面；避免遮擋、反光和晃動。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
            Box(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f)
                    .background(Color.Black, RoundedCornerShape(16.dp)),
                contentAlignment = Alignment.Center,
            ) {
                if (hasCameraPermission) {
                    AndroidView(
                        factory = { previewView },
                        modifier = Modifier.fillMaxSize(),
                    )
                } else {
                    Text(
                        "尚未取得相機權限",
                        color = Color.White,
                    )
                }
            }
            Text(
                "已拍 ${sessionFrames.size} / 6 張（至少 4 張）",
                style = MaterialTheme.typography.titleSmall,
            )
            LazyRow(
                modifier = Modifier.fillMaxWidth().height(84.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                items(sessionFrames, key = { it.filePath }) { frame ->
                    val thumbnail = remember(frame.filePath) {
                        BitmapFactory.decodeFile(frame.filePath)
                    }
                    Box(
                        modifier = Modifier
                            .width(72.dp)
                            .fillMaxHeight()
                            .background(MaterialTheme.colorScheme.surfaceVariant, RoundedCornerShape(8.dp)),
                    ) {
                        if (thumbnail != null) {
                            Image(
                                bitmap = thumbnail.asImageBitmap(),
                                contentDescription = "已拍攝照片",
                                contentScale = ContentScale.Crop,
                                modifier = Modifier.fillMaxSize(),
                            )
                        }
                        IconButton(
                            onClick = {
                                File(frame.filePath).delete()
                                val updated = capturedFrames.filterNot { it.filePath == frame.filePath }
                                vm.draftStore.frames = updated.toMutableList()
                                capturedFrames = updated
                            },
                            modifier = Modifier.align(Alignment.TopEnd).size(28.dp),
                        ) {
                            Icon(
                                Icons.Default.Delete,
                                contentDescription = "刪除照片",
                                tint = Color.White,
                            )
                        }
                    }
                }
            }
            captureError?.let {
                Text(it, color = MaterialTheme.colorScheme.error)
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Button(
                    onClick = {
                        if (!hasCameraPermission) {
                            permissionLauncher.launch(Manifest.permission.CAMERA)
                        } else if (!cameraReady) {
                            captureError = "相機尚未就緒，請稍候再試"
                        } else if (!capturing && sessionFrames.size < 6) {
                            capturing = true
                            captureError = null
                            val nextIndex = (sessionFrames.maxOfOrNull { it.idx } ?: -1) + 1
                            val dir = File(
                                context.filesDir,
                                "scans/${vm.draftStore.draftId}",
                            ).apply { mkdirs() }
                            val photoFile = File(
                                dir,
                                "${captureSession}_${nextIndex.toString().padStart(3, '0')}.jpg",
                            )
                            imageCapture.takePicture(
                                ImageCapture.OutputFileOptions.Builder(photoFile).build(),
                                ioExecutor,
                                object : ImageCapture.OnImageSavedCallback {
                                    override fun onImageSaved(
                                        outputFileResults: ImageCapture.OutputFileResults,
                                    ) {
                                        try {
                                            downscaleJpegInPlace(photoFile, maxEdge = 3000)
                                            Handler(Looper.getMainLooper()).post {
                                                val frame = LocalCapturedFrame(
                                                    idx = nextIndex,
                                                    session = captureSession,
                                                    filePath = photoFile.absolutePath,
                                                    azimuthDeg = 0f,
                                                    elevationDeg = 15f,
                                                    arPosition = null,
                                                )
                                                val updated = vm.draftStore.frames + frame
                                                vm.draftStore.frames = updated.toMutableList()
                                                capturedFrames = updated
                                                capturing = false
                                            }
                                        } catch (exception: Exception) {
                                            Handler(Looper.getMainLooper()).post {
                                                capturing = false
                                                captureError = "照片處理失敗：${exception.localizedMessage ?: "請重拍"}"
                                            }
                                        }
                                    }

                                    override fun onError(exception: ImageCaptureException) {
                                        Handler(Looper.getMainLooper()).post {
                                            capturing = false
                                            captureError = "拍照失敗：${exception.localizedMessage ?: "請重試"}"
                                        }
                                    }
                                },
                            )
                        }
                    },
                    enabled = !capturing && sessionFrames.size < 6,
                    modifier = Modifier.weight(1f).height(52.dp),
                ) {
                    Icon(Icons.Default.Camera, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text(if (capturing) "拍攝中…" else if (sessionFrames.size >= 6) "已達 6 張上限" else "拍攝照片")
                }
                Button(
                    onClick = onFinishedCapture,
                    enabled = sessionFrames.size >= 4 && !capturing,
                    modifier = Modifier.weight(1f).height(52.dp),
                ) {
                    Icon(Icons.Default.CheckCircle, contentDescription = null)
                    Spacer(Modifier.width(8.dp))
                    Text("確認 ${sessionFrames.size} 張")
                }
            }
        }
    }
}

@Composable
@OptIn(ExperimentalMaterial3Api::class)
@androidx.annotation.OptIn(ExperimentalCamera2Interop::class)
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

    fun takeFrame() {
        val sess = if (currentPhase == CapturePhase.RETAKE) vm.draftStore.retakeSession else currentPhase.sessionCode
        val idx = vm.draftStore.frames.count { it.session == sess }
        val dir = File(ctx.filesDir, "scans/${vm.draftStore.draftId}").apply { mkdirs() }
        val outFile = File(dir, "${sess}_${idx.toString().padStart(3, '0')}.jpg")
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

    if (showFlipDialog) {
        AlertDialog(
            onDismissRequest = {},
            icon = { Icon(Icons.Default.FlipCameraAndroid, contentDescription = null) },
            title = { Text("請將物品翻面") },
            text = {
                Text(
                    if (retakeMode) {
                        "第一階段完成！請將物品翻面放回中央，依補拍提示調整物品與鏡頭的相對視角，再手動拍攝不同側面。"
                    } else {
                        "第一階段完成！請將物品翻面放回中央，慢慢轉動物品並手持跟拍另一面。"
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
                            Surface(
                                color = Color(0xFFB45309).copy(alpha = 0.88f),
                                shape = RoundedCornerShape(10.dp),
                            ) {
                                Column(
                                    modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                    verticalArrangement = Arrangement.spacedBy(4.dp),
                                ) {
                                    Text(
                                        "以下是模型視角提示，與手機羅盤方向不一定相同；請依物品外觀人工調整後手動拍攝。",
                                        color = Color.White,
                                        style = MaterialTheme.typography.labelMedium,
                                    )
                                    vm.draftStore.retakeGuides.take(3).forEach { guide ->
                                        Text(
                                            "${guide.sector} • ${guide.elevation}：${guide.hint}",
                                            color = Color.White,
                                            style = MaterialTheme.typography.labelSmall,
                                        )
                                    }
                                    if (vm.draftStore.retakeGuides.isEmpty()) {
                                        Text(
                                            "請補拍未充分拍到的不同側面，建議至少拍攝 4 張清晰照片。",
                                            color = Color.White,
                                            style = MaterialTheme.typography.labelSmall,
                                        )
                                    }
                                }
                            }
                        }
                    } else if (isScanning) {
                        val (done, target) = remember(phaseProgressTick, currentPhase) { fastSelector.progress(currentPhase) }
                        val speedState = fastSelector.speedState(angularVel)
                        val azimuthSpan = remember(phaseProgressTick, currentPhase) { fastSelector.azimuthSpanDeg() }
                        FastScanOverlay(
                            done = done,
                            target = target,
                            azimuthSpan = azimuthSpan,
                            azimuthTarget = fastSelector.minimumAzimuthSpanDeg,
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
                            val (done, target) = fastSelector.progress(currentPhase)
                            Text(
                                if (retakeMode) {
                                    "補拍已拍 $capturedCount 張  •  清晰度 ${sharpness.toInt()}"
                                } else {
                                    "本階段 $done/$target  •  累計 $capturedCount 張  •  清晰度 ${sharpness.toInt()}"
                                },
                                color = Color.White,
                                style = MaterialTheme.typography.labelMedium,
                            )
                            Text(
                                if (retakeMode) {
                                    "請依文字提示人工調整物品與鏡頭的相對視角"
                                } else {
                                    "持手機實際繞物品移動 • 只轉物品或原地轉手機不足以確保 3D 覆蓋"
                                },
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
                            "持手機實際繞物品緩慢移動，鏡頭方位需至少覆蓋 240°；可同步慢慢轉動物品並保持置中。正放拍攝後翻面再繞拍，避免只在原地轉手機或只轉物品。",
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
                            Text("開始手持跟拍")
                        }
                    }
                } else {
                    if (!retakeMode && !fastSelector.hasSufficientAzimuthCoverage()) {
                        val azimuthSpan = fastSelector.azimuthSpanDeg().toInt()
                        Text(
                            if (fastSelector.isCaptureLimitReached(currentPhase)) {
                                "鏡頭方位覆蓋 $azimuthSpan° / ${fastSelector.minimumAzimuthSpanDeg.toInt()}°，已達影格上限；仍可繼續，但可能需要補拍，不會以照片動畫冒充 3D。"
                            } else {
                                "鏡頭方位覆蓋 $azimuthSpan° / ${fastSelector.minimumAzimuthSpanDeg.toInt()}°；請持手機繞物品移動。只轉物品不會增加此覆蓋。"
                            },
                            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
                            style = MaterialTheme.typography.bodySmall,
                            color = MaterialTheme.colorScheme.onSurfaceVariant,
                        )
                    }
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
                                onClick = { takeFrame() },
                            ) {
                                Icon(Icons.Default.Camera, contentDescription = null)
                                Spacer(Modifier.width(6.dp))
                                Text("手動拍攝")
                            }
                        } else {
                            Text(
                                "免按快門，慢速繞拍並轉動物品…",
                                style = MaterialTheme.typography.labelLarge,
                                color = MaterialTheme.colorScheme.primary,
                            )
                        }

                        val canFinishPhase = if (retakeMode) {
                            capturedCount >= 4
                        } else {
                            fastSelector.canFinishManually(currentPhase)
                        }
                        val isEarlyFinish = !retakeMode &&
                            fastSelector.totalFramesFor(currentPhase) < fastSelector.targetFor(currentPhase)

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
                                    !fastSelector.hasSufficientAzimuthCoverage() && fastSelector.isCaptureLimitReached(currentPhase) ->
                                        "覆蓋不足，仍繼續"
                                    isEarlyFinish -> "提前完成（影格不足）"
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
    azimuthSpan: Float,
    azimuthTarget: Float,
    elapsedSec: Int,
    speedState: SpeedState,
    modifier: Modifier = Modifier,
) {
    val speedLabel = when (speedState) {
        SpeedState.OK -> "自動連拍中 ✓"
        SpeedState.WAITING_MOTION -> "請持手機繞物品移動並轉動物品"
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
        Text(
            "鏡頭方位覆蓋 ${azimuthSpan.toInt()}° / ${azimuthTarget.toInt()}°",
            color = Color.White,
            style = MaterialTheme.typography.labelMedium,
        )
    }
}

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun MultiPhotoPreviewScreen(
    onBackToRetake: () -> Unit,
    onContinueToForm: () -> Unit,
    onQuickSubmitRetake: (String) -> Unit = {},
    vm: ScanViewModel = hiltViewModel(),
) {
    val ctx = LocalContext.current
    val frames = vm.draftStore.frames.toList()
    var selectedIndex by remember(vm.draftStore.draftId) { mutableIntStateOf(0) }
    val displayedIndex = selectedIndex.coerceIn(0, (frames.size - 1).coerceAtLeast(0))
    val photoPath = frames.getOrNull(displayedIndex)?.filePath
    val bmp: Bitmap? = remember(photoPath) { photoPath?.let(BitmapFactory::decodeFile) }

    Scaffold(
        topBar = { TopAppBar(title = { Text("確認物品照片") }) },
    ) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().padding(16.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                "確認每個角度都清晰完整。系統會逐張去背並保留多張照片供檢視與搜尋，不會合成 3D 模型或動畫。",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )

            ElevatedCard(
                modifier = Modifier
                    .fillMaxWidth()
                    .weight(1f),
            ) {
                Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                    if (bmp != null) {
                        Image(
                            bitmap = bmp.asImageBitmap(),
                            contentDescription = "物品照片",
                            contentScale = ContentScale.Fit,
                            modifier = Modifier.fillMaxSize(),
                        )
                    } else {
                        Text("尚無預覽照片")
                    }
                }
            }
            LazyRow(
                modifier = Modifier.fillMaxWidth().height(84.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                itemsIndexed(frames) { index, frame ->
                    val thumbnail = remember(frame.filePath) {
                        BitmapFactory.decodeFile(frame.filePath)
                    }
                    if (thumbnail != null) {
                        Image(
                            bitmap = thumbnail.asImageBitmap(),
                            contentDescription = "第 ${index + 1} 張照片",
                            contentScale = ContentScale.Crop,
                            modifier = Modifier
                                .width(72.dp)
                                .fillMaxHeight()
                                .background(
                                    if (index == displayedIndex) MaterialTheme.colorScheme.primaryContainer
                                    else MaterialTheme.colorScheme.surfaceVariant,
                                    RoundedCornerShape(8.dp),
                                )
                                .clickable { selectedIndex = index },
                        )
                    }
                }
            }

            OutlinedButton(
                onClick = onBackToRetake,
                modifier = Modifier.fillMaxWidth(),
            ) {
                Icon(Icons.Default.Refresh, contentDescription = null)
                Text("重拍照片")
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
                    Text("使用照片補拍（保留原拾獲資料）", fontWeight = FontWeight.Bold)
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
                Text("背景上傳照片並開始去背辨識", fontWeight = FontWeight.Bold)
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
    var pendingUploadId by remember(itemOrWorkKey) {
        mutableStateOf(itemOrWorkKey.removePrefix("pending:"))
    }
    var uploadError by remember(itemOrWorkKey) { mutableStateOf<String?>(null) }
    var hasSavedUploadRequest by remember(itemOrWorkKey) { mutableStateOf(false) }
    val statusResp by vm.itemStatus.collectAsState()
    val quickPreviewBitmap by vm.quickPreviewBitmap.collectAsState()
    val quickPreviewError by vm.quickPreviewError.collectAsState()
    val errorMsg by vm.error.collectAsState()
    val canRetryUpload = hasSavedUploadRequest &&
        resolvedItemId.isNotBlank() &&
        statusResp?.item_status in setOf("draft", "failed")

    LaunchedEffect(itemOrWorkKey, pendingUploadId) {
        vm.clearItemStatus()
        if (itemOrWorkKey.startsWith("pending:")) {
            val wid = try {
                UUID.fromString(pendingUploadId)
            } catch (_: IllegalArgumentException) {
                uploadError = "上傳工作識別碼無效，請返回後重新送出。"
                return@LaunchedEffect
            }
            val wm = WorkManager.getInstance(ctx)
            val initialInfo = withContext(Dispatchers.IO) {
                wm.getWorkInfoById(wid).get()
            }
            val info = if (initialInfo == null || initialInfo.state.isFinished) {
                initialInfo
            } else {
                wm.getWorkInfoByIdLiveData(wid).asFlow().first {
                    it?.state?.isFinished == true
                }
            }
            if (info == null) {
                uploadError = "找不到上傳工作，請返回後重新送出。"
                return@LaunchedEffect
            }
            hasSavedUploadRequest = vm.hasSavedUploadRequest(ctx, wid)
            val iid = info.outputData.getString(FrameUploadWorker.KEY_RESULT_ITEM_ID).orEmpty()
            if (iid.isNotBlank()) {
                resolvedItemId = iid
            }
            if (info.state != WorkInfo.State.SUCCEEDED) {
                uploadError = info.outputData.getString(FrameUploadWorker.KEY_ERROR)
                    ?: "照片上傳未完成，請檢查網路後重試。"
            } else if (iid.isBlank()) {
                uploadError = "上傳工作已結束，但伺服器未回傳物品編號。"
            } else {
                vm.clearSavedUploadRequest(ctx, wid)
            }
        }
        if (resolvedItemId.isNotBlank()) vm.pollItemStatus(resolvedItemId)
    }

    LaunchedEffect(resolvedItemId, statusResp?.preview_ready) {
        if (resolvedItemId.isNotBlank() && statusResp?.preview_ready == true) {
            vm.loadQuickPhotoPreview(resolvedItemId)
        }
    }

    Scaffold(topBar = { TopAppBar(title = { Text("正在處理") }) }) { pad ->
        Column(
            modifier = Modifier.padding(pad).fillMaxSize().verticalScroll(rememberScrollState()).padding(20.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            errorMsg?.let { err ->
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                    Text(err, color = MaterialTheme.colorScheme.onErrorContainer, modifier = Modifier.padding(12.dp))
                }
            }
            uploadError?.let { err ->
                Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                    Column(
                        modifier = Modifier.padding(12.dp),
                        verticalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Text(err, color = MaterialTheme.colorScheme.onErrorContainer)
                        if (canRetryUpload) {
                            Button(
                                onClick = {
                                    val previousId = runCatching { UUID.fromString(pendingUploadId) }.getOrNull()
                                    if (previousId == null) {
                                        uploadError = "上傳工作識別碼無效，請返回後重新送出。"
                                    } else {
                                        runCatching { vm.retryUpload(ctx, previousId) }
                                            .onSuccess {
                                                pendingUploadId = it
                                                uploadError = null
                                            }
                                            .onFailure {
                                                uploadError = "無法重新嘗試上傳：${it.localizedMessage ?: "請返回後重新送出。"}"
                                            }
                                    }
                                },
                            ) {
                                Text("重新嘗試上傳")
                            }
                        } else {
                            Text(
                                "目前狀態不可安全重送；請查看下方工作狀態或返回主頁。",
                                color = MaterialTheme.colorScheme.onErrorContainer,
                            )
                        }
                    }
                }
            }
            if (resolvedItemId.isBlank()) {
                if (uploadError == null) {
                    ProcessingOrbitalCard(
                        title = "正在處理",
                        subtitle = "正在平行壓縮並上傳照片至伺服器…",
                        progressPercent = null,
                    )
                    LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                } else {
                    Text("上傳未完成，可重試或返回主頁。")
                }
            } else {
                val st = statusResp
                val progress = (st?.job?.progress ?: 5) / 100f
                val isStillProcessing = st == null || st.item_status == "processing"
                if (isStillProcessing) {
                    val processingMessage = when (st?.job?.step) {
                        "queued" -> "正在等待背景 AI 引擎接手分析…"
                        "photo_processing" -> "正在去背、偵測文字並辨識物品特徵…"
                        else -> "正在處理照片並建立搜尋索引…"
                    }
                    ProcessingOrbitalCard(
                        title = "正在處理",
                        subtitle = processingMessage,
                        progressPercent = (progress * 100).toInt(),
                    )
                }
                LinearProgressIndicator(progress = { progress }, modifier = Modifier.fillMaxWidth())
                Text("物品編號：$resolvedItemId")
                Text("目前狀態：${st?.item_status ?: "processing"}（步驟：${st?.job?.step ?: "queued"} ${(progress * 100).toInt()}%）")
                if (st?.preview_ready == true) {
                    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
                        Column(
                            modifier = Modifier.padding(12.dp),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            Text("快速照片預覽已就緒", fontWeight = FontWeight.Bold)
                            Text(
                                "這是多角度實拍照片拼圖，不是 3D 模型，也不代表已通過品質檢核。",
                                style = MaterialTheme.typography.bodySmall,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                            )
                            if (quickPreviewBitmap != null) {
                                Image(
                                    bitmap = quickPreviewBitmap!!.asImageBitmap(),
                                    contentDescription = "多角度快速照片預覽",
                                    contentScale = ContentScale.Fit,
                                    modifier = Modifier.fillMaxWidth().heightIn(max = 320.dp),
                                )
                            } else if (quickPreviewError != null) {
                                Text(
                                    quickPreviewError!!,
                                    color = MaterialTheme.colorScheme.error,
                                )
                                OutlinedButton(
                                    onClick = { vm.loadQuickPhotoPreview(resolvedItemId) },
                                    modifier = Modifier.fillMaxWidth(),
                                ) {
                                    Text("重試載入預覽")
                                }
                            } else {
                                LinearProgressIndicator(modifier = Modifier.fillMaxWidth())
                                Text("正在載入預覽...")
                            }
                        }
                    }
                }
                if (st?.item_status == "available") {
                    val publishedMessage = when (st.render_mode) {
                        "photo" -> "物品照片已完成去背與特徵辨識，並已上架。"
                        else -> "物品照片已上架。"
                    }
                    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.primaryContainer)) {
                        Text(
                            publishedMessage,
                            modifier = Modifier.padding(14.dp),
                        )
                    }
                    Button(onClick = { onDoneAvailable(resolvedItemId) }, modifier = Modifier.fillMaxWidth()) {
                        Text("查看物品照片")
                    }
                } else if (st?.item_status == "needs_retake") {
                    Text(
                        if (st.render_mode == "photo") {
                            "照片處理需要重新拍攝（已補拍 ${st.retake_count} / 2 次）。請拍攝清楚且完整入鏡的物品照片："
                        } else {
                            "照片尚未通過影像品質檢查（已補拍 ${st.retake_count} / 2 次），請重新拍攝："
                        },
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
                            onClick = { vm.beginRetake(resolvedItemId) { onStartRetakeCapture() } },
                            modifier = Modifier.fillMaxWidth(),
                        ) { Text("重新拍攝照片（剩餘 ${2 - st.retake_count} 次）") }
                    }
                    OutlinedButton(
                        onClick = { vm.publishAsPhotoMode(resolvedItemId) },
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text("以現有照片上架") }
                } else if (st?.item_status == "failed" || st?.job?.status == "failed") {
                    Card(colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.errorContainer)) {
                        Column(modifier = Modifier.padding(14.dp)) {
                            Text(
                                "照片處理失敗，尚未上架。",
                                color = MaterialTheme.colorScheme.onErrorContainer,
                                fontWeight = FontWeight.Bold,
                            )
                            st?.job?.error?.takeIf { it.isNotBlank() }?.let {
                                Text(it, color = MaterialTheme.colorScheme.onErrorContainer)
                            }
                            Text(
                                "請檢查網路或伺服器狀態後重新送出照片。",
                                color = MaterialTheme.colorScheme.onErrorContainer,
                            )
                        }
                    }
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

@Composable
private fun ProcessingOrbitalCard(
    title: String,
    subtitle: String,
    progressPercent: Int?,
) {
    val infinite = rememberInfiniteTransition(label = "processingOrbital")
    val angle by infinite.animateFloat(
        initialValue = 0f,
        targetValue = 360f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 1350, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "orbitalRotation",
    )
    val pulse by infinite.animateFloat(
        initialValue = 0.86f,
        targetValue = 1.12f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 1050, easing = FastOutSlowInEasing),
            repeatMode = RepeatMode.Reverse,
        ),
        label = "orbitalPulse",
    )
    val dotPhase by infinite.animateFloat(
        initialValue = 0f,
        targetValue = 3.99f,
        animationSpec = infiniteRepeatable(
            animation = tween(durationMillis = 1200, easing = LinearEasing),
            repeatMode = RepeatMode.Restart,
        ),
        label = "dotPhase",
    )
    val dots = ".".repeat(dotPhase.toInt().coerceIn(0, 3))
    val primary = MaterialTheme.colorScheme.primary

    ElevatedCard(modifier = Modifier.fillMaxWidth()) {
        Column(
            modifier = Modifier.fillMaxWidth().padding(vertical = 22.dp, horizontal = 16.dp),
            horizontalAlignment = Alignment.CenterHorizontally,
            verticalArrangement = Arrangement.spacedBy(12.dp),
        ) {
            Box(modifier = Modifier.size(92.dp), contentAlignment = Alignment.Center) {
                Canvas(modifier = Modifier.fillMaxSize()) {
                    val baseR = size.minDimension * 0.36f
                    drawCircle(
                        color = primary.copy(alpha = 0.14f),
                        radius = baseR * pulse,
                    )
                    val arcSize = androidx.compose.ui.geometry.Size(baseR * 2f, baseR * 2f)
                    val topLeft = androidx.compose.ui.geometry.Offset(
                        (size.width - arcSize.width) / 2f,
                        (size.height - arcSize.height) / 2f,
                    )
                    drawArc(
                        color = primary,
                        startAngle = angle,
                        sweepAngle = 115f,
                        useCenter = false,
                        topLeft = topLeft,
                        size = arcSize,
                        style = Stroke(width = 6.dp.toPx(), cap = StrokeCap.Round),
                    )
                    drawArc(
                        color = primary.copy(alpha = 0.45f),
                        startAngle = angle + 180f,
                        sweepAngle = 75f,
                        useCenter = false,
                        topLeft = topLeft,
                        size = arcSize,
                        style = Stroke(width = 4.dp.toPx(), cap = StrokeCap.Round),
                    )
                }
                Text(
                    text = if (progressPercent != null) "$progressPercent%" else "AI",
                    style = MaterialTheme.typography.titleMedium,
                    fontWeight = FontWeight.Bold,
                    color = primary,
                )
            }
            Text(
                text = "$title$dots",
                style = MaterialTheme.typography.titleLarge,
                fontWeight = FontWeight.Bold,
            )
            Text(
                text = subtitle,
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
            )
        }
    }
}

