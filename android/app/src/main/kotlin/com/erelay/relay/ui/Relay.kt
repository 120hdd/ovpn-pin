package com.erelay.relay.ui

import android.content.Intent
import android.net.Uri
import androidx.activity.compose.BackHandler
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.CubicBezierEasing
import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.tween
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInVertically
import androidx.compose.animation.slideOutVertically
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.draw.drawWithContent
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Rect
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.PathEffect
import androidx.compose.ui.graphics.PathMeasure
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import com.erelay.relay.data.RelayCore
import com.erelay.relay.data.Said
import com.erelay.relay.data.TunnelPlan
import com.erelay.relay.data.Way
import com.erelay.relay.ui.theme.Mono
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.launch

/** Where the server's installer is: attached to every release, desktop and Android. */
const val RELAY_INSTALLER_URL =
    "https://github.com/ERelay/ovpn-pin/releases/latest/download/install-server.sh"
private const val RELAY_COMMAND =
    "curl -fsSL $RELAY_INSTALLER_URL | sudo bash -s -- YOUR.SERVER.IP"

/** What the relay chip shows: no key yet, a key with the relay off, or on. */
enum class RelayState { NOKEY, OFF, ON }

private val LED_OFF = Color(0xFF3A3B46)
private val LED_ON = Color(0xFF8FF3D9)
private val TRACE_EASE = CubicBezierEasing(0.45f, 0f, 0.2f, 1f)

/**
 * The relay chip, beside Change: the desktop's `.home-chip--relay`.
 *
 * Switched on, four hairlines run in from the two rounded ends along the top
 * and the bottom edge and meet in the middle (560ms); then the face fills and
 * the LED lights. Switched off, the same plays back quickly. It plays when
 * the state changes, never on the first drawing, so opening the app already
 * on does not perform it again. The LED's slot holds the plus while there is
 * no key, so the gap to the word is the same in every state.
 */
@Composable
fun RelayChip(state: RelayState, enabled: Boolean, host: String, onClick: () -> Unit) {
    val on = state == RelayState.ON
    // Milliseconds into the switch-on: 0 is off, 1300 is fully on.
    val t = remember { Animatable(if (on) 1300f else 0f) }
    var first by remember { mutableStateOf(true) }
    LaunchedEffect(on) {
        if (first) { first = false; t.snapTo(if (on) 1300f else 0f); return@LaunchedEffect }
        if (on) {
            t.snapTo(0f)
            t.animateTo(1300f, tween(1300, easing = LinearEasing))
        } else {
            t.animateTo(0f, tween(320, easing = LinearEasing))
        }
    }
    fun part(from: Float, span: Float) = ((t.value - from) / span).coerceIn(0f, 1f)
    val trace = TRACE_EASE.transform(part(0f, 560f))
    val fill = part(360f, 900f)
    val led = part(420f, 500f)
    val dashed = state == RelayState.NOKEY
    val fg = when {
        dashed -> Tone.textMuted
        else -> lerp(Tone.textMuted, Color(0xFFBFF5E6), fill)
    }
    val shape = CircleShape
    Box(
        Modifier
            .height(34.dp)
            .press(enabled, shape, sink = true, onClick = onClick)
            .clip(shape)
            .background(lerp(Color.Black.copy(alpha = 0.45f), Tone.mint.copy(alpha = 0.12f), fill))
            .drawWithContent {
                drawContent()
                val inset = 0.6.dp.toPx()
                val w = size.width - inset * 2
                val h = size.height - inset * 2
                val r = h / 2
                if (dashed) {
                    drawRoundRect(Tone.wash.copy(alpha = 0.3f), Offset(inset, inset), Size(w, h),
                        CornerRadius(r), style = Stroke(1.dp.toPx(),
                            pathEffect = PathEffect.dashPathEffect(floatArrayOf(4.dp.toPx(), 3.dp.toPx()))))
                    return@drawWithContent
                }
                // The resting hairline, under the lit one.
                drawRoundRect(Tone.wash.copy(alpha = 0.14f * (1f - trace)), Offset(inset, inset),
                    Size(w, h), CornerRadius(r), style = Stroke(1.dp.toPx()))
                if (trace <= 0.001f) return@drawWithContent
                val m = size.width / 2
                val left = inset
                val right = size.width - inset
                val top = inset
                val bottom = size.height - inset
                val mid = size.height / 2
                fun half(fromLeft: Boolean, upper: Boolean): Path = Path().apply {
                    val x0 = if (fromLeft) left else right
                    moveTo(x0, mid)
                    val oval = if (fromLeft) Rect(left, top, left + 2 * r, bottom)
                        else Rect(right - 2 * r, top, right, bottom)
                    // From the middle of the end cap, a quarter round to the edge.
                    val start = if (fromLeft) 180f else 0f
                    val sweep = when {
                        fromLeft && upper -> 90f
                        fromLeft -> -90f
                        upper -> -90f
                        else -> 90f
                    }
                    arcTo(oval, start, sweep, false)
                    lineTo(m, if (upper) top else bottom)
                }
                val stroke = Stroke(1.2.dp.toPx(), cap = StrokeCap.Round)
                for (path in listOf(half(true, true), half(true, false), half(false, true), half(false, false))) {
                    val measure = PathMeasure().apply { setPath(path, false) }
                    val piece = Path()
                    measure.getSegment(0f, measure.length * trace, piece, true)
                    drawPath(piece, Tone.mint.copy(alpha = 0.35f), style = Stroke(3.dp.toPx(), cap = StrokeCap.Round))
                    drawPath(piece, Tone.mint, style = stroke)
                }
            }
            .padding(horizontal = 13.dp)
            .semantics {
                role = Role.Switch
                contentDescription = if (dashed) "Upstream relay: add a key" else "Upstream relay through $host"
                stateDescription = if (on) "On" else "Off"
            },
        contentAlignment = Alignment.Center,
    ) {
        Row(Modifier.height(34.dp), verticalAlignment = Alignment.CenterVertically) {
            Box(Modifier.size(10.dp).drawBehind {
                if (dashed) {
                    val bar = 1.6.dp.toPx()
                    drawLine(fg, Offset(0f, size.height / 2), Offset(size.width, size.height / 2), bar, StrokeCap.Round)
                    drawLine(fg, Offset(size.width / 2, 0f), Offset(size.width / 2, size.height), bar, StrokeCap.Round)
                } else {
                    val c = lerp(LED_OFF, LED_ON, led)
                    if (led > 0f) drawCircle(androidx.compose.ui.graphics.Brush.radialGradient(
                        listOf(Tone.mint.copy(alpha = 0.55f * led), Color.Transparent),
                        center, size.minDimension), radius = size.minDimension)
                    drawCircle(c, radius = size.minDimension / 2 * 0.9f)
                }
            })
            Spacer(Modifier.width(8.dp))
            Text("Relay", style = Type.button.copy(fontSize = 14.sp, fontWeight = FontWeight.W700, color = fg),
                maxLines = 1)
        }
    }
}

private fun lerp(a: Color, b: Color, f: Float) = androidx.compose.ui.graphics.lerp(a, b, f)

/**
 * The key, asked for from the chip when there is none yet: a sheet from the
 * bottom edge to a third of the screen, the field with Paste and Save, and
 * the way to go and make one.
 */
@Composable
fun RelayKeySheet(open: Boolean, core: RelayCore, onClose: () -> Unit, onSaved: (String) -> Unit,
                  onSetup: () -> Unit) {
    AnimatedVisibility(open, enter = fadeIn(tween(200)), exit = fadeOut(tween(180))) {
        Box(Modifier.fillMaxSize().background(Color.Black.copy(alpha = if (Tone.light) 0.25f else 0.5f))
            .tap(onClick = onClose))
    }
    AnimatedVisibility(
        open,
        enter = slideInVertically(tween(380, easing = CubicBezierEasing(0.2f, 0.8f, 0.2f, 1f))) { it },
        exit = slideOutVertically(tween(180)) { it },
        modifier = Modifier.fillMaxSize(),
    ) {
        BackHandler(onBack = onClose)
        Box(Modifier.fillMaxSize(), contentAlignment = Alignment.BottomCenter) {
            val third = LocalConfiguration.current.screenHeightDp.dp / 3
            Column(
                Modifier
                    .fillMaxWidth()
                    .heightIn(min = third)
                    .clip(RoundedCornerShape(topStart = 22.dp, topEnd = 22.dp))
                    .background(Tone.surface)
                    .border(1.dp, Tone.wash.copy(alpha = 0.08f), RoundedCornerShape(topStart = 22.dp, topEnd = 22.dp))
                    .tap { }
                    .navigationBarsPadding()
                    .imePadding()
                    .padding(start = 20.dp, end = 20.dp, top = 10.dp, bottom = 16.dp),
            ) {
                Box(Modifier.align(Alignment.CenterHorizontally).size(36.dp, 4.dp).clip(CircleShape)
                    .background(Tone.wash.copy(alpha = 0.16f)))
                Spacer(Modifier.height(16.dp))
                Text("Add your relay key", style = Type.title.copy(fontSize = 19.sp))
                Spacer(Modifier.height(4.dp))
                Text("Paste the key your relay server printed when it was set up.",
                    style = Type.small.copy(color = Tone.textMuted))
                Spacer(Modifier.height(14.dp))
                KeyField(core, onSaved)
                Spacer(Modifier.weight(1f, fill = false).heightIn(min = 16.dp))
                Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.line))
                Row(Modifier.fillMaxWidth().padding(top = 12.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text("Don't have one? ", style = Type.small.copy(color = Tone.textMuted))
                    Row(Modifier.tap(onClick = onSetup).padding(vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically) {
                        Text("Set up a relay server", style = Type.small.copy(color = Tone.mint,
                            fontWeight = FontWeight.W600))
                        Spacer(Modifier.width(4.dp))
                        Icon(Glyph.chevRight, null, Modifier.size(13.dp), tint = Tone.mint)
                    }
                }
            }
        }
    }
}

/** One field, Paste and Save inside it - in the sheet and on the settings screen. */
@Composable
private fun KeyField(core: RelayCore, onSaved: (String) -> Unit) {
    val scope = rememberCoroutineScope()
    val clipboard = LocalClipboardManager.current
    var text by remember { mutableStateOf("") }
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf(false) }
    var focused by remember { mutableStateOf(false) }
    val shape = RoundedCornerShape(13.dp)
    Row(
        Modifier.fillMaxWidth().height(50.dp)
            .clip(shape)
            .background(Tone.card2)
            .border(1.dp, if (focused) Tone.teal else Color.Transparent, shape)
            .padding(start = 14.dp, end = 5.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        val style = TextStyle(fontFamily = Mono, fontSize = 13.sp, color = Tone.text)
        Box(Modifier.weight(1f)) {
            if (text.isEmpty()) Text("relay://…", style = style.copy(color = Tone.textOff))
            BasicTextField(text, { text = it.trim(); said = null }, singleLine = true, textStyle = style,
                cursorBrush = SolidColor(Tone.ok),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false),
                modifier = Modifier.fillMaxWidth().onFocusChanged { focused = it.hasFocus })
        }
        if (text.isEmpty()) {
            Row(Modifier.height(38.dp).tap {
                text = clipboard.getText()?.text?.trim().orEmpty()
            }.padding(horizontal = 10.dp), verticalAlignment = Alignment.CenterVertically) {
                Icon(Glyph.copy, null, Modifier.size(14.dp), tint = Tone.textMuted)
                Spacer(Modifier.width(6.dp))
                Text("Paste", style = Type.small.copy(color = Tone.textMuted, fontWeight = FontWeight.W600))
            }
        }
        val can = text.isNotEmpty() && !busy
        Box(
            Modifier.height(40.dp)
                .press(can, RoundedCornerShape(10.dp), sink = true) {
                    busy = true
                    scope.launch {
                        val r = core.importKey(text)
                        busy = false
                        if (r.ok) {
                            core.setWay(Way.SERVER_EXIT)
                            text = ""
                            said = null
                            onSaved(core.tunnel.value.domain)
                        } else said = r
                    }
                }
                .clip(RoundedCornerShape(10.dp))
                .background(if (can) Tone.mint else Tone.wash.copy(alpha = 0.08f))
                .padding(horizontal = 18.dp),
            contentAlignment = Alignment.Center,
        ) {
            Text(if (busy) "Saving…" else "Save", style = Type.button.copy(fontSize = 14.sp,
                fontWeight = FontWeight.W700, color = if (can) Tone.tealInk else Tone.textOff))
        }
    }
    said?.let { SaidLine(it.text, bad = !it.ok) }
}

/**
 * Settings → Upstream relay server: the key and what it says, a test, and
 * how to make one - the installer's link and the one line that runs it.
 */
@Composable
fun RelayScreen(core: RelayCore, tunnel: TunnelPlan) {
    val scope = rememberCoroutineScope()
    val context = LocalContext.current
    val way by core.way.collectAsStateWithLifecycle()
    var replacing by remember { mutableStateOf(false) }
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf(false) }
    val on = way == Way.SERVER_EXIT

    SetCap("Your relay")
    if (!tunnel.ready || replacing) {
        Pane {
            if (!tunnel.ready) {
                Text("With a relay, Relay reaches the exit you pick through your own server. Uploads " +
                    "stop stalling on lines that throttle the exit directly.",
                    style = Type.small.copy(color = Tone.textMuted))
                Spacer(Modifier.height(12.dp))
            }
            KeyField(core) { replacing = false; said = Said(true, "Saved. Press Test to check it carries.") }
        }
    }
    if (tunnel.ready) {
        Pane {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(9.dp).clip(CircleShape).background(
                    when {
                        said?.ok == false -> Tone.fail
                        on -> Tone.mint
                        else -> LED_OFF
                    }))
                Spacer(Modifier.width(12.dp))
                Column(Modifier.weight(1f)) {
                    Text(tunnel.domain, style = TextStyle(fontFamily = Mono, fontSize = 17.sp,
                        fontWeight = FontWeight.W600, color = Tone.text), maxLines = 1,
                        overflow = TextOverflow.Ellipsis)
                    Text((if (tunnel.transport == "ss") "Shadowsocks · port ${tunnel.ssPort + 1}"
                        else "WebSocket") + if (on) " · on" else " · off",
                        style = Type.rowNote)
                }
            }
            said?.let { SaidLine(it.text, bad = !it.ok) }
            Row(Modifier.fillMaxWidth().padding(top = 12.dp), verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(18.dp)) {
                LinkButton(if (busy) "Testing…" else "Test now", Tone.mint, enabled = !busy) {
                    busy = true
                    said = null
                    scope.launch { said = core.testTunnel(); busy = false }
                }
                LinkButton("Replace key", Tone.textMuted) { replacing = !replacing }
                Spacer(Modifier.weight(1f))
                LinkButton("Remove", Tone.fail) { said = core.forgetRelay().takeIf { !it.ok } }
            }
        }
    }

    SetCap("Run your own")
    Pane {
        Text("Any Ubuntu or Debian server you have root on. One script sets it up and prints your key " +
            "at the end.", style = Type.small.copy(color = Tone.textMuted))
        Spacer(Modifier.height(12.dp))
        Row(
            Modifier.fillMaxWidth()
                .press(shape = RoundedCornerShape(11.dp), sink = true) {
                    runCatching {
                        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(RELAY_INSTALLER_URL))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    }
                }
                .clip(RoundedCornerShape(11.dp))
                .background(Tone.mint.copy(alpha = 0.08f))
                .border(1.dp, Tone.mint.copy(alpha = 0.22f), RoundedCornerShape(11.dp))
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(Modifier.size(32.dp).clip(RoundedCornerShape(8.dp)).background(Tone.mint.copy(alpha = 0.14f)),
                contentAlignment = Alignment.Center) {
                Icon(Glyph.arrowDown, null, Modifier.size(16.dp), tint = Tone.mint)
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f)) {
                Text("install-server.sh", style = TextStyle(fontFamily = Mono, fontSize = 13.sp,
                    fontWeight = FontWeight.W600, color = Tone.text))
                Text("latest release · GitHub", style = Type.rowNote.copy(fontSize = 11.5.sp))
            }
            Text("Download", style = Type.small.copy(color = Tone.mint, fontWeight = FontWeight.W600))
        }
        Spacer(Modifier.height(10.dp))
        Box(Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Color.Black.copy(alpha = 0.45f))
            .border(1.dp, Tone.wash.copy(alpha = 0.07f), RoundedCornerShape(10.dp))) {
            Text("$ $RELAY_COMMAND", style = TextStyle(fontFamily = Mono, fontSize = 11.5.sp,
                lineHeight = 17.sp, color = Tone.textMuted),
                modifier = Modifier.padding(start = 12.dp, end = 46.dp, top = 10.dp, bottom = 10.dp))
            Box(Modifier.align(Alignment.TopEnd).padding(6.dp).size(32.dp)
                .press(shape = RoundedCornerShape(8.dp), sink = true) {
                    core.copy(RELAY_COMMAND)
                    said = Said(true, "Copied the install command. Run it on the server as root.")
                }
                .clip(RoundedCornerShape(8.dp)).background(Tone.wash.copy(alpha = 0.06f)),
                contentAlignment = Alignment.Center) {
                Icon(Glyph.copy, "Copy the command", Modifier.size(14.dp), tint = Tone.textMuted)
            }
        }
        Text("Lost the key? On the server: cat /etc/relay/key", style = Type.small.copy(color = Tone.textOff,
            fontSize = 11.5.sp), modifier = Modifier.padding(top = 10.dp))
    }
}

@Composable
private fun LinkButton(text: String, color: Color, enabled: Boolean = true, onClick: () -> Unit) {
    Text(text, style = Type.small.copy(color = if (enabled) color else color.copy(alpha = 0.5f),
        fontWeight = FontWeight.W600),
        modifier = Modifier.tap(enabled, onClick).padding(vertical = 6.dp))
}
