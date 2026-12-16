package com.erelay.relay.ui

import android.content.Context
import android.graphics.BitmapFactory
import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.BlendMode
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ColorFilter
import androidx.compose.ui.graphics.ColorMatrix
import androidx.compose.ui.graphics.CompositingStrategy
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.IntSize

/*
 * The large flags of the home screen, drawn as the desktop draws them: the
 * whole 4:3 flag (app/ui/flags, rendered to 320x240 WebP in assets/cloth),
 * with flag-silk.png laid over it in hard light so it reads as cloth with
 * folds rather than a flat picture, and faded out at its edges by a mask.
 */

private val cloths = HashMap<String, ImageBitmap?>()
private var silk: ImageBitmap? = null

private fun load(context: Context, path: String): ImageBitmap? = try {
    context.assets.open(path).use { BitmapFactory.decodeStream(it) }?.asImageBitmap()
} catch (e: Exception) {
    null
}

private fun clothBitmap(context: Context, code: String): ImageBitmap? {
    val c = code.lowercase().take(2)
    if (c.length != 2) return null
    synchronized(cloths) {
        if (cloths.containsKey(c)) return cloths[c]
        // The core folds gb into uk, and the file is uk.webp, as on the
        // desktop - this asked for gb.webp, so Britain never had its cloth.
        // Either name finds it.
        val got = listOf(c, when (c) { "uk" -> "gb"; "gb" -> "uk"; else -> c }).distinct()
            .firstNotNullOfOrNull { load(context, "cloth/$it.webp") }
        cloths[c] = got
        return got
    }
}

private fun silkBitmap(context: Context): ImageBitmap? {
    silk?.let { return it }
    return load(context, "flag-silk.png").also { silk = it }
}

/** How the flag fades: a mask over it, alpha 1 where it shows. */
enum class Fade { CARD, WASH }

/**
 * A country's flag as cloth, covering the box (cropped to its middle), faded
 * by [fade]. Nothing at all for a code with no flag.
 */
@Composable
fun Cloth(code: String, modifier: Modifier, fade: Fade, dim: Float = 0.85f) {
    val context = LocalContext.current
    val flag = remember(code) { clothBitmap(context, code) } ?: return
    val folds = remember { silkBitmap(context) }
    // brightness(0.85) saturate(0.95), as the card's flag in app.css.
    val tone = remember(dim) {
        ColorFilter.colorMatrix(ColorMatrix().apply {
            setToSaturation(0.95f)
            val k = ColorMatrix(floatArrayOf(
                dim, 0f, 0f, 0f, 0f,
                0f, dim, 0f, 0f, 0f,
                0f, 0f, dim, 0f, 0f,
                0f, 0f, 0f, 1f, 0f))
            timesAssign(k)
        })
    }
    Canvas(modifier.graphicsLayer { compositingStrategy = CompositingStrategy.Offscreen }) {
        drawCover(flag, colorFilter = tone)
        folds?.let { drawCover(it, alpha = 0.42f, blend = BlendMode.Hardlight, stretch = true) }
        when (fade) {
            Fade.CARD -> {
                // Shade top and bottom, as cloth lit from the front...
                drawRect(Brush.verticalGradient(0f to Color.Black.copy(alpha = 0.22f), 0.22f to Color.Transparent,
                    0.7f to Color.Transparent, 1f to Color.Black.copy(alpha = 0.3f)))
                // ...and fade in from the left, out toward the right edge.
                drawRect(Brush.horizontalGradient(0f to Color.Transparent, 0.42f to Color.Black,
                    0.72f to Color.Black, 1f to Color.Transparent), blendMode = BlendMode.DstIn)
            }
            Fade.WASH -> drawRect(
                Brush.radialGradient(0f to Color.Black, 0.3f to Color.Black, 0.8f to Color.Transparent,
                    center = Offset(size.width / 2, size.height * 0.4f), radius = size.maxDimension * 0.62f),
                blendMode = BlendMode.DstIn)
        }
    }
}

/** The picture scaled to cover the whole box and cropped to its middle; or stretched to it. */
private fun DrawScope.drawCover(
    img: ImageBitmap, alpha: Float = 1f, blend: BlendMode = BlendMode.SrcOver,
    colorFilter: ColorFilter? = null, stretch: Boolean = false,
) {
    val w = img.width.toFloat()
    val h = img.height.toFloat()
    val (sx, sy, sw, sh) = if (stretch) listOf(0f, 0f, w, h) else {
        val k = maxOf(size.width / w, size.height / h)
        val cw = size.width / k
        val ch = size.height / k
        listOf((w - cw) / 2, (h - ch) / 2, cw, ch)
    }
    drawImage(img, IntOffset(sx.toInt(), sy.toInt()), IntSize(sw.toInt().coerceAtLeast(1), sh.toInt().coerceAtLeast(1)),
        dstSize = IntSize(size.width.toInt(), size.height.toInt()), alpha = alpha, blendMode = blend,
        colorFilter = colorFilter)
}
