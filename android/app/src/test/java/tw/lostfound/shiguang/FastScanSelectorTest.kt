package tw.lostfound.shiguang

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import tw.lostfound.shiguang.ui.scan.CapturePhase
import tw.lostfound.shiguang.ui.scan.FastScanSelector
import tw.lostfound.shiguang.ui.scan.LocalCapturedFrame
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
    fun stationaryPhoneTurntableRotationCannotComplete3dPhase() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 10f)

        // The item rotates, but the phone remains stationary.
        for (step in 0 until 120) {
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
        }
        assertTrue(sel.totalFramesFor(CapturePhase.UPRIGHT) >= sel.targetFor(CapturePhase.UPRIGHT))
        assertEquals(0f, sel.azimuthSpanDeg(), 0.01f)
        assertFalse(sel.isPhaseComplete(CapturePhase.UPRIGHT))
        assertFalse(sel.hasSufficientAzimuthCoverage())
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

    @Test
    fun phaseNeedsFrameTargetAndCameraAzimuthCoverage() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 0f)

        for (frame in 0 until 40) {
            val azimuth = frame * 6f
            sel.commit(
                CapturePhase.UPRIGHT,
                LocalCapturedFrame(frame, "A", "/tmp/partial_$frame.jpg", azimuth, 35f),
                syntheticPatch(azimuth),
                1000L + frame * 300L,
            )
        }

        assertTrue(sel.totalFramesFor(CapturePhase.UPRIGHT) >= sel.targetFor(CapturePhase.UPRIGHT))
        assertTrue(sel.azimuthSpanDeg() < sel.minimumAzimuthSpanDeg)
        assertFalse(sel.isPhaseComplete(CapturePhase.UPRIGHT))
    }

    @Test
    fun insufficientCoverageHasBoundedCaptureAndExplicitManualFinish() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 0f)
        val limit = sel.targetFor(CapturePhase.UPRIGHT) + 8

        for (frame in 0 until limit) {
            sel.commit(
                CapturePhase.UPRIGHT,
                LocalCapturedFrame(frame, "A", "/tmp/limit_$frame.jpg", 0f, 35f),
                syntheticPatch(frame * 12f),
                1000L + frame * 300L,
            )
        }

        assertTrue(sel.isCaptureLimitReached(CapturePhase.UPRIGHT))
        assertFalse(sel.shouldCapture(
            CapturePhase.UPRIGHT,
            0f,
            35f,
            80.0,
            128.0,
            0.1f,
            syntheticPatch(180f),
            20000L,
        ))
        assertTrue(sel.canFinishManually(CapturePhase.UPRIGHT))
        assertEquals(sel.targetFor(CapturePhase.UPRIGHT), sel.progress(CapturePhase.UPRIGHT).first)
    }

    @Test
    fun repeatedVisualPatternDoesNotCompleteBeforeCaptureTarget() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 10f)
        val firstRoi = syntheticPatch(0f)

        for (frame in 0 until 20) {
            val roi = if (frame == 19) firstRoi else syntheticPatch(frame * 24f)
            sel.commit(
                CapturePhase.UPRIGHT,
                LocalCapturedFrame(frame, "A", "/tmp/repeat_$frame.jpg", 10f, 35f),
                roi,
                1000L + frame * 300L,
            )
        }

        assertFalse(sel.isPhaseComplete(CapturePhase.UPRIGHT))
        assertTrue(sel.azimuthSpanDeg() < 90f)
    }

    @Test
    fun phoneHeadingSpanAloneDoesNotCompleteBeforeFrameTarget() {
        val sel = FastScanSelector()
        sel.beginPhase(CapturePhase.UPRIGHT, 0f)

        for (frame in 0 until 20) {
            val azimuth = frame * 18f
            sel.commit(
                CapturePhase.UPRIGHT,
                LocalCapturedFrame(frame, "A", "/tmp/orbit_$frame.jpg", azimuth, 35f),
                syntheticPatch(azimuth),
                1000L + frame * 300L,
            )
        }

        assertTrue(sel.azimuthSpanDeg() >= 300f)
        assertFalse(sel.isPhaseComplete(CapturePhase.UPRIGHT))
    }
}
