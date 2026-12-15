package com.erelay.relay.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.Dp
import com.erelay.relay.ui.theme.Tone

/*
 * The three companies, drawn the same way everywhere - the desktop's
 * "Provider marks, in their own colours" in app.css, with the same numbers.
 *
 * A tile is the company the way an app sits on a home screen: its own dark
 * ground and its mark in its own ink, the same in either theme. A mark with
 * no tile takes [brandColor], which the light theme darkens for contrast.
 * Windscribe is white on navy because that is its logo.
 */

fun brandMark(provider: String): ImageVector = when (provider) {
    "windscribe" -> Glyph.windscribe
    "nordvpn" -> Glyph.nordvpn
    "firefox" -> Glyph.firefox
    else -> Glyph.surfshark
}

/** A mark standing on the page. */
fun brandColor(provider: String): Color = when (provider) {
    "windscribe" -> Tone.windscribe
    "nordvpn" -> Tone.nordvpn
    "firefox" -> Tone.firefox
    else -> Tone.surfshark
}

private fun tileOf(provider: String): Color = when (provider) {
    "windscribe" -> Color(0xFF16263C)
    "nordvpn" -> Color(0xFF10224A)
    "firefox" -> Color(0xFF3B1F0C)
    else -> Color(0xFF0A3A3C)
}

private fun inkOf(provider: String): Color = when (provider) {
    "windscribe" -> Color.White
    "nordvpn" -> Color(0xFF5B95FF)
    "firefox" -> Color(0xFFFFAB63)
    else -> Color(0xFF36D4CC)
}

/** How much of the tile the mark fills: Windscribe's carries its own frame. */
private fun fill(provider: String): Float = when (provider) {
    "windscribe" -> 0.74f
    "nordvpn" -> 0.64f
    "firefox" -> 0.66f
    else -> 0.62f
}

/** The company's tile, [size] square. */
@Composable
fun BrandTile(provider: String, size: Dp, modifier: Modifier = Modifier) {
    val shape = RoundedCornerShape(size * 0.29f)
    Box(
        modifier.size(size).clip(shape).background(tileOf(provider))
            .border(androidx.compose.ui.unit.Dp.Hairline, Color.White.copy(alpha = 0.08f), shape),
        contentAlignment = Alignment.Center,
    ) {
        Icon(brandMark(provider), null, Modifier.size(size * fill(provider)), tint = inkOf(provider))
    }
}
