package tw.lostfound.shiguang

import org.junit.Assert.*
import org.junit.Test
import tw.lostfound.shiguang.core.network.PinnedTrustManager
import tw.lostfound.shiguang.core.network.certSha256Hex
import tw.lostfound.shiguang.core.network.parsePairQr
import tw.lostfound.shiguang.ui.scan.CapturePhase
import tw.lostfound.shiguang.ui.scan.SphericalCoverageTracker
import java.security.cert.CertificateException

class CoreUnitTest {

    @Test
    fun parsePairQr_normalizesUrlsAndSha() {
        val sha = "A".repeat(64)
        val raw = """{"lan":"https://192.168.1.50:8443/","wan":"https://demo.ddns.net:8443/","sha256":"${sha.chunked(2).joinToString(":")}"}"""
        val parsed = parsePairQr(raw)
        assertEquals("https://192.168.1.50:8443", parsed.lan)
        assertEquals("https://demo.ddns.net:8443", parsed.wan)
        assertEquals("a".repeat(64), parsed.sha256)
    }

    @Test(expected = IllegalArgumentException::class)
    fun parsePairQr_rejectsShortFingerprint() {
        parsePairQr("""{"lan":"https://192.168.1.50:8443","sha256":"abcd"}""")
    }

    @Test(expected = CertificateException::class)
    fun pinnedTrustManager_rejectsEmptyChain() {
        val tm = PinnedTrustManager { "a".repeat(64) }
        tm.checkServerTrusted(emptyArray(), "RSA")
    }

    @Test
    fun sphericalTracker_autoTriggersAndRespectsAngularDelta() {
        val tracker = SphericalCoverageTracker()
        val b1 = tracker.shouldAutoTrigger(
            phase = CapturePhase.UPRIGHT,
            azDeg = 10f,
            elDeg = 12f,
            sharpness = 120.0,
            brightness = 130.0,
            angularVelRad = 0.1f,
            nowMs = 1000L,
        )
        assertNotNull(b1)
        tracker.markCaptured(b1, 10f, 12f, 1000L)

        // Same angle (<10 deg delta) -> rejected even after time passes
        val tooClose = tracker.shouldAutoTrigger(
            phase = CapturePhase.UPRIGHT,
            azDeg = 13f,
            elDeg = 12f,
            sharpness = 120.0,
            brightness = 130.0,
            angularVelRad = 0.1f,
            nowMs = 2000L,
        )
        assertNull(tooClose)

        // Move > 10 deg to next sector -> triggers cleanly
        val b2 = tracker.shouldAutoTrigger(
            phase = CapturePhase.UPRIGHT,
            azDeg = 28f,
            elDeg = 12f,
            sharpness = 120.0,
            brightness = 130.0,
            angularVelRad = 0.1f,
            nowMs = 2000L,
        )
        assertNotNull(b2)
        assertNotEquals(b1!!.id, b2!!.id)

        // Phase 2 flipped has 48 buckets (24 + 24)
        assertEquals(0 to 48, tracker.phaseProgress(CapturePhase.FLIPPED))
    }
}
