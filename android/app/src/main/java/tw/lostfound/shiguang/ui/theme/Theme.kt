package tw.lostfound.shiguang.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

val DeepTeal = Color(0xFF0F766E)
val DeepTealDark = Color(0xFF115E59)
val TealContainer = Color(0xFFCCFBF1)
val WarmAmber = Color(0xFFF59E0B)
val AmberContainer = Color(0xFFFEF3C7)
val SurfaceBg = Color(0xFFF8FAFC)
val CardSurface = Color(0xFFFFFFFF)
val SlateInk = Color(0xFF0F172A)
val SlateMuted = Color(0xFF64748B)
val DangerRed = Color(0xFFDC2626)
val SuccessGreen = Color(0xFF16A34A)

private val ShiguangColorScheme = lightColorScheme(
    primary = DeepTeal,
    onPrimary = Color.White,
    primaryContainer = TealContainer,
    onPrimaryContainer = DeepTealDark,
    secondary = WarmAmber,
    onSecondary = Color(0xFF451A03),
    secondaryContainer = AmberContainer,
    background = SurfaceBg,
    onBackground = SlateInk,
    surface = CardSurface,
    onSurface = SlateInk,
    surfaceVariant = Color(0xFFF1F5F9),
    onSurfaceVariant = SlateMuted,
    error = DangerRed,
)

private val ShiguangTypography = Typography(
    headlineLarge = TextStyle(fontSize = 28.sp, fontWeight = FontWeight.Bold, letterSpacing = (-0.5).sp),
    headlineSmall = TextStyle(fontSize = 22.sp, fontWeight = FontWeight.Bold),
    titleLarge = TextStyle(fontSize = 18.sp, fontWeight = FontWeight.SemiBold),
    titleMedium = TextStyle(fontSize = 16.sp, fontWeight = FontWeight.SemiBold),
    bodyLarge = TextStyle(fontSize = 15.sp, lineHeight = 22.sp),
    bodyMedium = TextStyle(fontSize = 13.5.sp, lineHeight = 20.sp),
    labelMedium = TextStyle(fontSize = 12.sp, fontWeight = FontWeight.Medium),
)

@Composable
fun ShiguangTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = ShiguangColorScheme,
        typography = ShiguangTypography,
        content = content,
    )
}
