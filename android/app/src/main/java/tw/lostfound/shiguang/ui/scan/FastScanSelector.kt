package tw.lostfound.shiguang.ui.scan

import kotlin.math.abs
import kotlin.math.hypot
import kotlin.math.max
import kotlin.math.sqrt

enum class SpeedState { WAITING_MOTION, OK, TOO_FAST }

class FastScanSelector(
    val targetUpright: Int = 32,
    val targetFlipped: Int = 24,
    val minIntervalMs: Long = 220L,
    val maxAngularVel: Float = 1.6f,
    val minSharpness: Double = 32.0,
    val maxInterFrameMad: Float = 0.22f,
    val minVisualDelta: Float = 0.045f,
    val minGyroDeltaDeg: Float = 8.5f,
) {
    private val framesByPhase = mutableMapOf<CapturePhase, MutableList<LocalCapturedFrame>>()
    private var firstRoi: FloatArray? = null
    private var lastSavedRoi: FloatArray? = null
    private var prevRoi: FloatArray? = null
    private var lastSavedAz: Float? = null
    private var lastSavedEl: Float? = null
    private var lastSavedMs: Long = 0L
    private var hadMotionSinceLastSave: Boolean = false
    private var peakDistFromFirst: Float = 0f
    private var lastDistFromFirst: Float = 0f
    private var lastInterFrameMad: Float = 0f
    private val azHistory = mutableListOf<Float>()

    fun beginPhase(phase: CapturePhase, currentAzDeg: Float) {
        framesByPhase[phase] = mutableListOf()
        firstRoi = null
        lastSavedRoi = null
        prevRoi = null
        lastSavedAz = currentAzDeg
        lastSavedEl = null
        lastSavedMs = 0L
        hadMotionSinceLastSave = false
        peakDistFromFirst = 0f
        lastDistFromFirst = 0f
        lastInterFrameMad = 0f
        azHistory.clear()
    }

    fun shouldCapture(
        phase: CapturePhase,
        azDeg: Float,
        elDeg: Float,
        sharpness: Double,
        brightness: Double,
        angularVel: Float,
        roi: FloatArray,
        nowMs: Long,
    ): Boolean {
        val interMad = if (prevRoi != null && prevRoi!!.size == roi.size) mad(roi, prevRoi!!) else 0f
        prevRoi = roi
        lastInterFrameMad = interMad
        if (interMad >= 0.022f) {
            hadMotionSinceLastSave = true
        }

        if (phase == CapturePhase.RETAKE || isPhaseComplete(phase)) return false
        if (angularVel > maxAngularVel || interMad > maxInterFrameMad) return false
        if (sharpness < minSharpness || brightness !in 25.0..242.0) return false
        if (lastSavedMs > 0L && nowMs - lastSavedMs < minIntervalMs) return false

        val list = framesByPhase[phase]
        if (list.isNullOrEmpty()) return true

        val gyroDelta = hypot(
            SphericalCoverageTracker.angularDiffDeg(azDeg, lastSavedAz ?: azDeg).toDouble(),
            (elDeg - (lastSavedEl ?: elDeg)).toDouble(),
        ).toFloat()
        val visDelta = if (lastSavedRoi != null && lastSavedRoi!!.size == roi.size) {
            mad(roi, lastSavedRoi!!)
        } else {
            1f
        }
        val gyroNovel = gyroDelta >= minGyroDeltaDeg
        val visNovel = visDelta >= minVisualDelta && (interMad >= 0.008f || hadMotionSinceLastSave)
        return gyroNovel || visNovel
    }

    fun commit(
        phase: CapturePhase,
        frame: LocalCapturedFrame,
        roi: FloatArray,
        nowMs: Long,
    ) {
        framesByPhase.getOrPut(phase) { mutableListOf() }.add(frame)
        if (firstRoi == null) {
            firstRoi = roi
        } else if (firstRoi!!.size == roi.size) {
            lastDistFromFirst = mad(roi, firstRoi!!)
            if (lastDistFromFirst > peakDistFromFirst) {
                peakDistFromFirst = lastDistFromFirst
            }
        }
        lastSavedRoi = roi
        lastSavedAz = frame.azimuthDeg
        lastSavedEl = frame.elevationDeg
        lastSavedMs = nowMs
        hadMotionSinceLastSave = false
        azHistory.add(frame.azimuthDeg)
    }

    fun targetFor(phase: CapturePhase): Int = when (phase) {
        CapturePhase.UPRIGHT -> targetUpright
        CapturePhase.FLIPPED -> targetFlipped
        CapturePhase.RETAKE -> 4
    }

    fun totalFramesFor(phase: CapturePhase): Int = framesByPhase[phase]?.size ?: 0

    fun progress(phase: CapturePhase): Pair<Int, Int> = totalFramesFor(phase) to targetFor(phase)

    fun azimuthSpanDeg(): Float {
        if (azHistory.size < 2) return 0f
        val sorted = azHistory.map { normAz(it) }.sorted()
        var maxGap = 360f - sorted.last() + sorted.first()
        for (i in 0 until sorted.size - 1) {
            val g = sorted[i + 1] - sorted[i]
            if (g > maxGap) maxGap = g
        }
        return (360f - maxGap).coerceIn(0f, 360f)
    }

    fun isPhaseComplete(phase: CapturePhase): Boolean {
        val n = totalFramesFor(phase)
        if (n >= targetFor(phase)) return true
        if (azimuthSpanDeg() < 90f) {
            val minLoopFrames = if (phase == CapturePhase.UPRIGHT) 20 else 16
            if (n >= minLoopFrames && peakDistFromFirst >= 0.18f && lastDistFromFirst <= peakDistFromFirst * 0.52f) {
                return true
            }
        }
        return false
    }

    fun speedState(angularVel: Float): SpeedState = when {
        angularVel > 1.25f || lastInterFrameMad > maxInterFrameMad -> SpeedState.TOO_FAST
        angularVel < 0.12f && lastInterFrameMad < 0.008f && !hadMotionSinceLastSave -> SpeedState.WAITING_MOTION
        else -> SpeedState.OK
    }

    fun framesFor(phase: CapturePhase): List<LocalCapturedFrame> =
        framesByPhase[phase]?.toList() ?: emptyList()

    fun finalFrames(): List<LocalCapturedFrame> {
        val out = mutableListOf<LocalCapturedFrame>()
        for (phase in listOf(CapturePhase.UPRIGHT, CapturePhase.FLIPPED)) {
            framesFor(phase).forEachIndexed { idx, frame ->
                out += frame.copy(idx = idx)
            }
        }
        return out
    }

    companion object {
        fun normAz(deg: Float): Float = ((deg % 360f) + 360f) % 360f

        fun mad(a: FloatArray, b: FloatArray): Float {
            val n = minOf(a.size, b.size)
            if (n == 0) return 0f
            var sum = 0f
            for (i in 0 until n) {
                sum += abs(a[i] - b[i])
            }
            return sum / n.toFloat()
        }

        fun normalizePatch(raw: FloatArray): FloatArray {
            if (raw.isEmpty()) return raw
            var mean = 0f
            for (v in raw) mean += v
            mean /= raw.size.toFloat()

            var varSum = 0f
            for (v in raw) {
                val d = v - mean
                varSum += d * d
            }
            val std = sqrt(varSum / raw.size.toFloat())
            val denom = max(std, 4f)
            return FloatArray(raw.size) { i -> (raw[i] - mean) / denom }
        }
    }
}
