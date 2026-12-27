package app.mirrormere.android.ui.theme

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

object MirrormereColors {
    val Bg = Color(0xFF1A1B26)
    val BgElevated = Color(0xFF24283B)
    val SurfaceVariant = Color(0xFF2F3549)
    val Fg = Color(0xFFC0CAF5)
    val FgMuted = Color(0xFF828BB8)
    val Accent = Color(0xFF7AA2F7)
    val Border = Color(0xFF3B4261)
    val Success = Color(0xFF9ECE6A)
    val Warning = Color(0xFFE0AF68)
    val Danger = Color(0xFFF7768E)
    val StarGold = Color(0xFFFBBF24)
}

private val TokyoNightScheme = darkColorScheme(
    primary = MirrormereColors.Accent,
    onPrimary = Color(0xFF11121A),
    secondary = MirrormereColors.Warning,
    onSecondary = Color(0xFF11121A),
    background = MirrormereColors.Bg,
    onBackground = MirrormereColors.Fg,
    surface = MirrormereColors.BgElevated,
    onSurface = MirrormereColors.Fg,
    surfaceVariant = MirrormereColors.SurfaceVariant,
    onSurfaceVariant = MirrormereColors.FgMuted,
    outline = MirrormereColors.Border,
    error = MirrormereColors.Danger,
    onError = Color(0xFF11121A),
)

@Composable
fun MirrormereTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = TokyoNightScheme,
        content = content,
    )
}
