package tw.lostfound.shiguang.ui.scan

import kotlinx.serialization.Serializable
import tw.lostfound.shiguang.core.network.dto.RetakeGuideDto
import java.io.File
import javax.inject.Inject
import javax.inject.Singleton
import kotlin.math.abs

enum class CapturePhase(val sessionCode: String, val label: String) {
    UPRIGHT("A", "第一階段：物品正放"),
    FLIPPED("B", "第二階段：翻面補拍"),
    RETAKE("R", "補拍遺漏角度"),
}

data class RingBucket(
    val id: String,
    val phase: CapturePhase,
    val ringIndex: Int, // 0=10deg, 1=35deg, 2=60deg, 3=top
    val sectorIndex: Int,
    val sectorCount: Int,
    val targetElevDeg: Float,
    var captured: Boolean = false,
)

@Serializable
data class LocalCapturedFrame(
    val idx: Int,
    val session: String,
    val filePath: String,
    val azimuthDeg: Float,
    val elevationDeg: Float,
    val arPosition: List<Float>? = null,
)

class SphericalCoverageTracker(
    private val retakeMode: Boolean = false,
    private val retakeSession: String = "R1",
    private val targetSectors: List<Pair<Float, Float>> = emptyList(), // (azDeg, elDeg)
) {
    val buckets: MutableList<RingBucket> = buildInitialBuckets()
    private var lastShotAz: Float? = null
    private var lastShotEl: Float? = null
    private var lastShotMs: Long = 0L

    private fun buildInitialBuckets(): MutableList<RingBucket> {
        val list = mutableListOf<RingBucket>()
        if (retakeMode) {
            val targets = targetSectors.ifEmpty { listOf(0f to 20f, 90f to 20f, 180f to 20f, -90f to 20f) }
            targets.forEachIndexed { idx, (_, el) ->
                list += RingBucket("R_$idx", CapturePhase.RETAKE, 0, idx, targets.size, el)
            }
            return list
        }
        // Phase 1 Upright: 10° (24), 35° (24), 60° (16), Top (4) = 68 slots
        repeat(24) { s -> list += RingBucket("A_0_$s", CapturePhase.UPRIGHT, 0, s, 24, 10f) }
        repeat(24) { s -> list += RingBucket("A_1_$s", CapturePhase.UPRIGHT, 1, s, 24, 35f) }
        repeat(16) { s -> list += RingBucket("A_2_$s", CapturePhase.UPRIGHT, 2, s, 16, 60f) }
        repeat(4) { s -> list += RingBucket("A_3_$s", CapturePhase.UPRIGHT, 3, s, 4, 80f) }
        // Phase 2 Mandatory Flip: 10° (24), 35° (24) = 48 slots
        repeat(24) { s -> list += RingBucket("B_0_$s", CapturePhase.FLIPPED, 0, s, 24, 10f) }
        repeat(24) { s -> list += RingBucket("B_1_$s", CapturePhase.FLIPPED, 1, s, 24, 35f) }
        return list
    }

    fun phaseBuckets(phase: CapturePhase): List<RingBucket> = buckets.filter { it.phase == phase }

    fun phaseProgress(phase: CapturePhase): Pair<Int, Int> {
        val list = phaseBuckets(phase)
        return list.count { it.captured } to list.size
    }

    fun matchBucket(phase: CapturePhase, azDeg: Float, elDeg: Float): RingBucket? {
        val normAz = ((azDeg % 360f) + 360f) % 360f
        val candidates = phaseBuckets(phase)
        if (candidates.isEmpty()) return null
        if (phase == CapturePhase.RETAKE) {
            return candidates.filter { !it.captured }.minByOrNull { b ->
                val targetAz = if (b.sectorIndex < targetSectors.size) ((targetSectors[b.sectorIndex].first % 360f) + 360f) % 360f else 0f
                angularDiffDeg(normAz, targetAz) + abs(elDeg - b.targetElevDeg) * 0.5f
            }
        }
        val ring = when {
            phase == CapturePhase.UPRIGHT && elDeg >= 70f -> 3
            phase == CapturePhase.UPRIGHT && elDeg >= 48f -> 2
            elDeg >= 23f -> 1
            else -> 0
        }
        val inRing = candidates.filter { it.ringIndex == ring }
        if (inRing.isEmpty()) return null
        val n = inRing.size
        val idx = ((normAz / 360f) * n).toInt().coerceIn(0, n - 1)
        return inRing[idx]
    }

    fun shouldAutoTrigger(
        phase: CapturePhase,
        azDeg: Float,
        elDeg: Float,
        sharpness: Double,
        brightness: Double,
        angularVelRad: Float,
        nowMs: Long,
    ): RingBucket? {
        if (nowMs - lastShotMs < 350L) return null
        if (sharpness < 45.0 || brightness !in 28.0..238.0 || angularVelRad > 0.55f) return null
        val bucket = matchBucket(phase, azDeg, elDeg) ?: return null
        if (bucket.captured) return null

        val prevAz = lastShotAz
        val prevEl = lastShotEl
        if (prevAz != null && prevEl != null) {
            val delta = kotlin.math.hypot(angularDiffDeg(azDeg, prevAz).toDouble(), (elDeg - prevEl).toDouble())
            if (delta < 10.0) return null
        }
        return bucket
    }

    fun markCaptured(bucket: RingBucket?, azDeg: Float, elDeg: Float, nowMs: Long) {
        bucket?.captured = true
        lastShotAz = azDeg
        lastShotEl = elDeg
        lastShotMs = nowMs
    }

    fun fillRemainingForPhase(phase: CapturePhase) {
        // Explicit manual override if a user finishes remaining shots manually
        buckets.filter { it.phase == phase }.forEach { it.captured = true }
    }

    companion object {
        fun angularDiffDeg(a: Float, b: Float): Float {
            val d = abs(((a - b) % 360f + 540f) % 360f - 180f)
            return d
        }
    }
}

@Singleton
class ScanDraftStore @Inject constructor() {
    var draftId: String = ""
    var frames: MutableList<LocalCapturedFrame> = mutableListOf()
    var retakeItemId: String? = null
    var retakeSession: String = "R1"
    var retakeGuides: List<RetakeGuideDto> = emptyList()
    var retakeTargets: List<Pair<Float, Float>> = emptyList()
    var retakeFoundAt: String? = null
    var retakeLocationId: Int? = null
    var retakeStorageSlot: String? = null
    var retakeNotes: String? = null
    var arCoreSupported: Boolean = false
    var lastCaptureSeconds: Int = 0

    fun resetNewScan(id: String) {
        draftId = id
        frames.clear()
        retakeItemId = null
        retakeGuides = emptyList()
        retakeTargets = emptyList()
        retakeFoundAt = null
        retakeLocationId = null
        retakeStorageSlot = null
        retakeNotes = null
        lastCaptureSeconds = 0
    }

    fun sortedFor360Spin(): List<LocalCapturedFrame> {
        val phaseA = frames.filter { it.session == "A" }
        val base = phaseA.ifEmpty { frames }
        if (base.size < 4) return base.sortedBy { it.idx }
        val sortedAz = base.map { ((it.azimuthDeg % 360f) + 360f) % 360f }.sorted()
        var maxGap = 360f - sortedAz.last() + sortedAz.first()
        for (i in 0 until sortedAz.size - 1) {
            val g = sortedAz[i + 1] - sortedAz[i]
            if (g > maxGap) maxGap = g
        }
        val span = 360f - maxGap
        return if (span >= 120f) {
            base.sortedBy { ((it.azimuthDeg % 360f) + 360f) % 360f }
        } else {
            base.sortedBy { it.idx }
        }
    }

    fun clearFiles() {
        frames.forEach { runCatching { File(it.filePath).delete() } }
        frames.clear()
    }
}
