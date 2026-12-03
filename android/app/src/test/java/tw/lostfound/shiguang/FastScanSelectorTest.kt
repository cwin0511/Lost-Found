package tw.lostfound.shiguang

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import tw.lostfound.shiguang.ui.scan.CapturePhase
import tw.lostfound.shiguang.ui.scan.FastScanSelector
import tw.lostfound.shiguang.ui.scan.LocalCapturedFrame
import tw.lostfound.shiguang.ui.scan.ScanDraftStore
import tw.lostfound.shiguang.ui.scan.SpeedState
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.sin

class FastScanSelectorTest {

    private fun syntheticPatch(angleDeg: Float): FloatArray {
        val rad = angleDeg * (PI.toFloat() / 180f)
        val raw = FloatArray(32 * 32)
        for (y in 0 until 32) {
            val ny = (y - 16f) / 16f
            for (x in 0 until 32) {
                val nx = (x - 16f) / 16f
                val rx = nx * cos(rad) - ny * sin(rad)
                val ry = nx * sin(rad) + ny * cos(rad)
                raw[y * 32 + x] = 128f + 50f * sin(rx * 3.1f) + 35f * cos(ry * 2.4f)
            }
        }
        return FastScanSelector.normalizePatch(raw)
    }

    @Test
    fun stationaryPhoneTurntableRotationCompletesUnder30sAndPreservesOrder() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 10f)
        var phaseADoneSec = -1f

        // 10 fps, stationary camera (az=10, el=35), item rotates 360 deg in 12s
        for (step in 0 until 120) {
            val t = step * 0.1f
            val itemAngle = step * 3f
            val roi = syntheticPatch(itemAngle)
            val nowMs = 1000L + step * 100L
            if (sel.shouldCapture(CapturePhase.UPRIGHT, 10f, 35f, 75.0, 128.0, 0.02f, roi, nowMs)) {
                sel.commit(
                    CapturePhase.UPRIGHT,
                    LocalCapturedFrame(step, "A", "/tmp/A_$step.jpg", 10f, 35f),
                    roi,
                    nowMs,
                )
            }
            if (sel.isPhaseComplete(CapturePhase.UPRIGHT) && phaseADoneSec < 0f) {
                phaseADoneSec = t
            }
        }
        assertTrue("Phase A should complete <= 12s, got $phaseADoneSec", phaseADoneSec in 0f..12f)

        sel.beginPhase(CapturePhase.FLIPPED, 10f)
        var phaseBDoneSec = -1f
        for (step in 0 until 90) {
            val t = step * 0.1f
            val itemAngle = step * 4f
            val roi = syntheticPatch(itemAngle)
            val nowMs = 20000L + step * 100L
            if (sel.shouldCapture(CapturePhase.FLIPPED, 10f, 35f, 75.0, 128.0, 0.02f, roi, nowMs)) {
                sel.commit(
                    CapturePhase.FLIPPED,
                    LocalCapturedFrame(step, "B", "/tmp/B_$step.jpg", 10f, 35f),
                    roi,
                    nowMs,
                )
            }
            if (sel.isPhaseComplete(CapturePhase.FLIPPED) && phaseBDoneSec < 0f) {
                phaseBDoneSec = t
            }
        }
        assertTrue("Phase B should complete <= 9s, got $phaseBDoneSec", phaseBDoneSec in 0f..9f)
        assertTrue("Total scan < 25s", phaseADoneSec + phaseBDoneSec < 25f)

        val finalFrames = sel.finalFrames()
        val aFrames = finalFrames.filter { it.session == "A" }
        val bFrames = finalFrames.filter { it.session == "B" }
        assertEquals((0 until aFrames.size).toList(), aFrames.map { it.idx })
        assertEquals((0 until bFrames.size).toList(), bFrames.map { it.idx })

        val store = ScanDraftStore()
        store.frames = finalFrames.toMutableList()
        val spinOrder = store.sortedFor360Spin()
        assertEquals((0 until aFrames.size).toList(), spinOrder.map { it.idx })
    }

    @Test
    fun stationaryPhoneHandTurnAndReleaseRejectsHandAndDeduplicatesIdle() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 0f)

        // Frame 0: initial steady frame
        val r0 = syntheticPatch(0f)
        assertTrue(sel.shouldCapture(CapturePhase.UPRIGHT, 0f, 30f, 80.0, 128.0, 0.01f, r0, 1000L))
        sel.commit(CapturePhase.UPRIGHT, LocalCapturedFrame(0, "A", "/tmp/0.jpg", 0f, 30f), r0, 1000L)

        // Hand actively moving in front of camera -> high interFrameMad -> rejected
        val handBlur = FloatArray(32 * 32) { i -> if (i % 2 == 0) 2.5f else -2.5f }
        assertFalse(sel.shouldCapture(CapturePhase.UPRIGHT, 0f, 30f, 80.0, 128.0, 0.01f, handBlur, 1300L))
        assertEquals(SpeedState.TOO_FAST, sel.speedState(0.01f))

        // Hand releases after turning item by ~20 deg -> small interMad, large visDelta -> accepted
        val r20 = syntheticPatch(20f)
        sel.shouldCapture(CapturePhase.UPRIGHT, 0f, 30f, 80.0, 128.0, 0.01f, r20, 1600L) // seed prevRoi
        assertTrue(sel.shouldCapture(CapturePhase.UPRIGHT, 0f, 30f, 80.0, 128.0, 0.01f, r20, 1900L))
        sel.commit(CapturePhase.UPRIGHT, LocalCapturedFrame(1, "A", "/tmp/1.jpg", 0f, 30f), r20, 1900L)

        // Sitting motionless afterwards captures 0 duplicates
        for (i in 1..10) {
            assertFalse(
                sel.shouldCapture(
                    CapturePhase.UPRIGHT,
                    0f,
                    30f,
                    80.0,
                    128.0,
                    0.01f,
                    r20,
                    1900L + i * 300L,
                )
            )
        }
        assertEquals(SpeedState.WAITING_MOTION, sel.speedState(0.01f))
    }

    @Test
    fun movingCameraAroundStationaryItemCompletesCleanly() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 0f)
        val staticRoi = syntheticPatch(0f)

        for (step in 0 until 45) {
            val az = step * 9f
            val nowMs = 1000L + step * 250L
            if (sel.shouldCapture(CapturePhase.UPRIGHT, az, 30f, 80.0, 128.0, 0.6f, staticRoi, nowMs)) {
                sel.commit(
                    CapturePhase.UPRIGHT,
                    LocalCapturedFrame(step, "A", "/tmp/orb_$step.jpg", az, 30f),
                    staticRoi,
                    nowMs,
                )
            }
        }
        assertTrue(sel.azimuthSpanDeg() > 200f)
        assertTrue(sel.isPhaseComplete(CapturePhase.UPRIGHT))
    }
}
