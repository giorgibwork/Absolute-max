package com.omega.harness.ui

import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

// T3 Code pitch zinc-black monochrome palette
val T3Canvas = Color(0xFF09090B)
val T3Surface = Color(0xFF141417)
val T3Pill = Color(0xFF18181B)
val T3Border = Color(0xFF27272A)
val T3Text = Color(0xFFFAFAFA)
val T3Muted = Color(0xFFA1A1AA)
val T3Dim = Color(0xFF71717A)
val T3Green = Color(0xFF22C55E)
val T3Red = Color(0xFFEF4444)
val T3Amber = Color(0xFFF59E0B)

private val T3DarkScheme = darkColorScheme(
    primary = T3Text,
    onPrimary = T3Canvas,
    background = T3Canvas,
    onBackground = T3Text,
    surface = T3Surface,
    onSurface = T3Text,
    surfaceVariant = T3Pill,
    onSurfaceVariant = T3Muted,
    outline = T3Border,
    error = T3Red,
)

@Composable
fun OmegaTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = T3DarkScheme,
        content = content,
    )
}
