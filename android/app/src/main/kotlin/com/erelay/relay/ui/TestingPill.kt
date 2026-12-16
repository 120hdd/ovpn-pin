package com.erelay.relay.ui

import androidx.compose.animation.core.FastOutSlowInEasing
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.snap
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.erelay.relay.data.QUICK
import com.erelay.relay.data.ReachRun
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.delay
import kotlin.math.cos
import kotlin.math.sin

private val FILL = Brush.horizontalGradient(listOf(Color(0xFF1FCF8F), Color(0xFF22BFAE)))
private val INK = Color(0xFF04201A)

/**
 * Testing servers, as the desktop's pill in the country list: which servers
 * are alive on this line, over the whole list, signing in to nothing.
 *
 * At rest a quiet chip. Running, it is filled - a saturated teal that leans
 * green - with dark ink, and the numbers in it are the progress; the needle of
 * its gauge, and only the needle, turns by how far the run has got. When it
 * ends it ticks, says how many are alive, and goes back to being a chip.
 * Holding it says what it is for.
 */
@Composable
fun TestingPill(reach: ReachRun, onRun: () -> Unit, onStop: () -> Unit, onHold: () -> Unit,
                relay: Boolean = false) {
    val running = reach.running && reach.code == QUICK
    val other = reach.running && reach.code != QUICK
    var ticked by remember { mutableStateOf(false) }
    LaunchedEffect(reach.doneAt) {
        if (reach.doneAt > 0L && !running) {
            ticked = true
            delay(2400)
            ticked = false
        }
    }
    val lit = running || ticked

    // Forwards in one smooth move per step; back to nothing in one snap.
    val target = if (running) reach.progress else if (ticked) 1f else 0f
    val p by animateFloatAsState(target,
        if (target == 0f) snap() else tween(900, easing = FastOutSlowInEasing), label = "needle")
    val fill by animateFloatAsState(if (lit) 1f else 0f, tween(350), label = "fill")
    val tick by animateFloatAsState(if (ticked) 1f else 0f, tween(300), label = "tick")
    // With the relay on, the run dials from the server: the pill wears the
    // relay chip's green line, as the card on Home does.
    val relayLine by animateFloatAsState(if (relay) 1f else 0f, tween(420), label = "relayLine")

    val label = when {
        ticked -> "${reach.answered} alive"
        running -> when {
            reach.again > 0 -> "Testing ${reach.again} left"
            else -> "Testing ${reach.done}/${reach.total}"
        }
        else -> "Testing servers"
    }
    val ink = lerp(Tone.text, INK, fill)
    val shape = CircleShape
    Row(
        Modifier
            .height(36.dp)
            .alpha(if (other) 0.45f else 1f)
            .clip(shape)
            .background(Tone.card)
            .border(1.dp + 0.5.dp * relayLine,
                lerp(Tone.wash.copy(alpha = 0.1f), Tone.teal.copy(alpha = 0.85f), relayLine)
                    .let { it.copy(alpha = it.alpha * (1f - fill)) }, shape)
            .background(FILL, alpha = fill)
            .pointerInput(running, other) {
                detectTapGestures(
                    onTap = { if (running) onStop() else if (!other) onRun() },
                    onLongPress = { onHold() },
                )
            }
            .padding(start = 11.dp, end = 14.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Gauge(p, tick, tint = if (lit) INK else Tone.teal)
        Spacer(Modifier.width(7.dp))
        Text(label, style = Type.strong.copy(fontSize = 12.5.sp, color = ink), maxLines = 1)
    }
}

private fun lerp(a: Color, b: Color, t: Float) = Color(
    a.red + (b.red - a.red) * t, a.green + (b.green - a.green) * t,
    a.blue + (b.blue - a.blue) * t, a.alpha + (b.alpha - a.alpha) * t)

/**
 * The dial and its needle, drawn on the same 24-unit grid as the desktop's
 * icon: an arc centred on (12, 14), radius 10, from the lower left over the
 * top to the lower right, and a needle from the centre. At nothing the needle
 * lies along the lower left end of the arc; at everything, the lower right.
 * [tick] draws a check over it as the dial goes.
 */
@Composable
private fun Gauge(progress: Float, tick: Float, tint: Color) {
    Canvas(Modifier.size(17.dp)) {
        val s = size.width / 24f
        val stroke = Stroke(2f * s, cap = StrokeCap.Round, join = StrokeJoin.Round)
        val dial = 1f - tick
        if (dial > 0f) {
            drawArc(tint.copy(alpha = dial), 150f, 240f, false,
                Offset(2f * s, 4f * s), Size(20f * s, 20f * s), style = stroke)
            val a = Math.toRadians((150.0 + 240.0 * progress.coerceIn(0f, 1f)))
            val centre = Offset(12f * s, 14f * s)
            val len = 5.66f * s
            drawLine(tint.copy(alpha = dial), centre,
                Offset(centre.x + len * cos(a).toFloat(), centre.y + len * sin(a).toFloat()),
                strokeWidth = 2f * s, cap = StrokeCap.Round)
        }
        if (tick > 0f) {
            val check = Path().apply {
                moveTo(20f * s, 6f * s); lineTo(9f * s, 17f * s); lineTo(4f * s, 12f * s)
            }
            drawPath(check, tint.copy(alpha = tick), style = stroke)
        }
    }
}
