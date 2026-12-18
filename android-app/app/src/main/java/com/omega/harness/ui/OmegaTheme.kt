package com.omega.harness.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val OmegaBg = Color(0xFF07090E)
val OmegaSurface = Color(0xFF111622)
val OmegaSurfaceAlt = Color(0xFF171E2E)
val OmegaAccent = Color(0xFF4F8CFF)
val OmegaPass = Color(0xFF22C55E)
val OmegaVeto = Color(0xFFEF4444)
val OmegaMuted = Color(0xFF8C98B3)

private val OmegaDarkScheme = darkColorScheme(
    primary = OmegaAccent,
    onPrimary = Color.White,
    background = OmegaBg,
    onBackground = Color(0xFFE8EDF7),
    surface = OmegaSurface,
    onSurface = Color(0xFFE8EDF7),
    surfaceVariant = OmegaSurfaceAlt,
    onSurfaceVariant = OmegaMuted,
    error = OmegaVeto,
)

@Composable
fun OmegaTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = OmegaDarkScheme,
        content = content,
    )
}
