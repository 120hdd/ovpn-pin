package com.erelay.relay.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.shadow
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import com.erelay.relay.data.Conn
import com.erelay.relay.data.Mode
import com.erelay.relay.data.Place
import com.erelay.relay.data.Traffic
import com.erelay.relay.data.Way
import com.erelay.relay.orb.OrbStage
import com.erelay.relay.ui.theme.Shape
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import com.erelay.relay.ui.theme.toneOf

/** Everything the main screen draws, gathered by [Root] from the core's flows. */
data class HomeState(
    val conn: Conn,
    val realIp: Place?,
    val realIpAsked: Boolean,
    val seen: Place?,
    val seenFailed: Boolean,
    val traffic: Traffic,
    val way: Way,
    val tunnelReady: Boolean,
    val picked: String,
    val pickLabel: String,
    val countries: Int,
    val serverCount: Int,
    val loaded: Boolean,
    val hasCredentials: Boolean,
    val deadCount: Int,
    val hint: String,
    val hintBad: Boolean,
    val feel: com.erelay.relay.data.Feel = com.erelay.relay.data.Feel(),
    /** Every country on offer, by code: the nodes the route globe lights. */
    val known: Set<String> = emptySet(),
    /** Your relay server's address, when a key is saved. */
    val relayHost: String = "",
    /** What the app has said, oldest first, and how many of those the bell has shown. */
    val notes: List<com.erelay.relay.data.Note> = emptyList(),
    val notesSeen: Int = 0,
) {
    /** Whether the chosen way out has what it needs to start. */
    val canStart get() = when (way) {
        Way.PROVIDER -> hasCredentials && serverCount > 0
        Way.SERVER -> tunnelReady
        Way.SERVER_EXIT -> tunnelReady && hasCredentials && serverCount > 0
    }

    /** The relay chip: no key, a key and off, or on. */
    val relay get() = when {
        !tunnelReady -> RelayState.NOKEY
        way == Way.SERVER_EXIT -> RelayState.ON
        else -> RelayState.OFF
    }
}

@Composable
fun Home(
    s: HomeState,
    orbPaused: Boolean,
    onLog: () -> Unit,
    onSettings: () -> Unit,
    onWay: (Way) -> Unit,
    onRelay: () -> Unit,
    onNotesRead: () -> Unit,
    onNotesClear: () -> Unit,
    onPick: () -> Unit,
    onAct: () -> Unit,
    onCopy: (String) -> Unit,
    onReconnect: () -> Unit = {},
    update: com.erelay.relay.data.RelayCore.UpdateState? = null,
    onUpdate: () -> Unit = {},
) {
    Backdrop {
        // The flag, faint and large behind the top half: .home-wash.
        val washCode = homeCountry(s)
        val wash by androidx.compose.animation.core.animateFloatAsState(
            if (s.conn.mode == Mode.ON) Tone.palette.flagWashOn else Tone.palette.flagWash,
            tween(400), label = "wash")
        if (washCode.isNotEmpty()) {
            AnimatedContent(washCode, transitionSpec = {
                fadeIn(tween(900)) togetherWith fadeOut(tween(900))
            }, label = "wash") { code ->
                Cloth(code, Modifier.fillMaxWidth().height(500.dp).offset(y = (-10).dp)
                    .graphicsLayer { alpha = wash }, Fade.WASH)
            }
        }
        BoxWithConstraints(Modifier.fillMaxSize().statusBarsPadding().navigationBarsPadding()) {
            // The desktop window is a fixed 400x740; a phone is taller. The
            // spare height goes to the orb's stage, and the orb grows into
            // it, rather than to a band of empty background. What the rest
            // needs is measured, not guessed from the screen's height - a
            // large font setting makes the card under the orb twice as
            // tall - and only when even the smallest orb does not fit in
            // what they leave does the screen scroll.
            val screen = maxHeight
            val scroll = rememberScrollState()
            // A tablet gets the phone's column, in the middle of the screen.
            Box(
                Modifier
                    .align(Alignment.TopCenter)
                    .widthIn(max = CONTENT_MAX)
                    .fillMaxSize()
                    .verticalScroll(scroll, enabled = scroll.maxValue > 0)
                    .padding(horizontal = 16.dp),
            ) {
                FillColumn(screen, flex = 1, least = ORB_LEAST) {
                    Header(s, onLog, onSettings, onNotesRead, onNotesClear, update, onUpdate)
                    Stage(s, orbPaused, onAct, onReconnect)
                    Meter(s)
                    ConnCard(s, onWay, onPick, onCopy, onRelay)
                    GoButton(s.conn.mode, enabled = s.conn.mode == Mode.BUSY || s.conn.mode == Mode.ON || s.canStart,
                        onAct)
                    Hint(s.hint, s.hintBad)
                }
            }
        }
    }
}

/** The country the home screen is about: where it comes out once on, else where it is meant to. */
private fun homeCountry(s: HomeState): String =
    if (s.way == Way.SERVER) "" else
    ((if (s.conn.mode == Mode.ON) s.seen?.country else null) ?: countryOfPick(s.picked))
        .lowercase().takeIf { it.length == 2 && it.all(Char::isLetter) } ?: ""

/** The bar: the mark and the name, and the three buttons. `.bar`. */
@Composable
private fun Header(s: HomeState, onLog: () -> Unit, onSettings: () -> Unit,
                   onNotesRead: () -> Unit, onNotesClear: () -> Unit,
                   update: com.erelay.relay.data.RelayCore.UpdateState?, onUpdate: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        RelayMark(Modifier.size(30.dp))
        Spacer(Modifier.width(11.dp))
        // The buttons are measured first and the name takes what they leave,
        // so a large font setting cannot push Settings off the edge.
        Row(Modifier.weight(1f), verticalAlignment = Alignment.CenterVertically) {
            androidx.compose.foundation.text.BasicText("Relay",
                style = Type.strong.copy(fontSize = 20.sp, fontWeight = FontWeight.W700, letterSpacing = (-0.2).sp),
                maxLines = 1, softWrap = false, modifier = Modifier.weight(1f, fill = false),
                autoSize = FitText(20.sp, floor = 14.dp))
            if (update != null) {
                Spacer(Modifier.width(9.dp))
                UpdatePill(update, onUpdate)
            }
        }
        Box {
            BarButton(Glyph.activity, "What is using the connection", onLog)
            if (s.traffic.live && s.traffic.downRate + s.traffic.upRate > 512) {
                Box(Modifier.align(Alignment.TopEnd).offset((-9).dp, 9.dp).size(6.dp)
                    .clip(CircleShape).background(Tone.mint))
            }
        }
        // The desktop's bell: what the app has said, with the unread count.
        Bell(s.notes, s.notesSeen, onNotesRead, onNotesClear)
        BarButton(Glyph.settings, "Settings", onSettings)
    }
}

/**
 * A newer release is out: the desktop's `.bar__update`. Only there while
 * GitHub says so; pressed, it downloads and opens Android's installer.
 */
@Composable
private fun UpdatePill(u: com.erelay.relay.data.RelayCore.UpdateState, onClick: () -> Unit) {
    val busy = u.phase.isNotEmpty()
    val bad = u.error.isNotEmpty() && !busy
    val label = when {
        u.phase == "downloading" -> if (u.percent >= 0) "${u.percent}%" else "Downloading"
        u.phase == "installing" -> "Installing"
        bad -> "Update failed · retry"
        else -> "Update ${u.latest}"
    }
    Row(
        Modifier.height(26.dp)
            .clip(RoundedCornerShape(50))
            .background(if (bad) Tone.fail else if (busy) Tone.mint.copy(alpha = 0.6f) else Tone.mint)
            .press(!busy, RoundedCornerShape(50), onClick = onClick)
            .padding(start = 8.dp, end = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Glyph.arrowDown, null, Modifier.size(13.dp), tint = Tone.tealInk)
        Spacer(Modifier.width(4.dp))
        Text(label, maxLines = 1,
            style = Type.small.copy(fontSize = 12.sp, fontWeight = FontWeight.W700, color = Tone.tealInk))
    }
}

/** `.icon` in the bar: a 44dp target, the glyph muted, lit on a press. */
@Composable
private fun BarButton(icon: androidx.compose.ui.graphics.vector.ImageVector, label: String, onClick: () -> Unit,
                      enabled: Boolean = true) {
    Box(
        Modifier.size(44.dp)
            .press(enabled, RoundedCornerShape(11.dp), sink = true, onClick = onClick)
            .clip(RoundedCornerShape(11.dp)),
        contentAlignment = Alignment.Center,
    ) { Icon(icon, label, Modifier.size(21.dp), tint = Tone.textMuted) }
}

/** The eyebrow's row over the orb, and the smallest orb under it. */
private val ORB_LABEL = 30.dp
private val ORB_LEAST = ORB_LABEL + 170.dp + 30.dp

/**
 * A column [height] tall, its [flex]th child given whatever the others leave
 * it, but never less than [least]. When the others leave less, the column is
 * taller than [height] and whatever holds it scrolls.
 */
@Composable
private fun FillColumn(height: androidx.compose.ui.unit.Dp, flex: Int, least: androidx.compose.ui.unit.Dp,
                       content: @Composable () -> Unit) {
    androidx.compose.ui.layout.Layout(content) { measurables, constraints ->
        val loose = constraints.copy(minHeight = 0, maxHeight = androidx.compose.ui.unit.Constraints.Infinity)
        val placed = arrayOfNulls<androidx.compose.ui.layout.Placeable>(measurables.size)
        measurables.forEachIndexed { i, m -> if (i != flex) placed[i] = m.measure(loose) }
        val rest = placed.sumOf { it?.height ?: 0 }
        val h = maxOf(least.roundToPx(), height.roundToPx() - rest)
        placed[flex] = measurables[flex].measure(loose.copy(minHeight = h, maxHeight = h))
        val width = constraints.maxWidth
        layout(width, rest + h) {
            var y = 0
            for (p in placed) {
                p!!.place((width - p.width) / 2, y)
                y += p.height
            }
        }
    }
}

@Composable
private fun Stage(s: HomeState, orbPaused: Boolean, onAct: () -> Unit, onReconnect: () -> Unit) {
    val mode = s.conn.mode
    val status = statusOf(s)
    BoxWithConstraints(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
        // Sized by scale, not by layout. When the meter slides in on
        // connect the space left changes every frame, and an orb laid out
        // at each new size snapped smaller - and made its GL surface
        // reallocate its buffers mid-animation, which was the stutter on
        // every connect and disconnect. The surface keeps the largest
        // size it has needed and the shrink is a smooth scale of it.
        val meta = 30.dp
        val target = minOf(maxWidth * 0.92f, maxHeight - ORB_LABEL - meta).coerceIn(170.dp, 400.dp)
        var full by remember { mutableStateOf(target) }
        if (target > full) full = target
        val shown by androidx.compose.animation.core.animateDpAsState(target,
            tween(900, easing = androidx.compose.animation.core.FastOutSlowInEasing), label = "orbSize")
        Column(horizontalAlignment = Alignment.CenterHorizontally) {
            // SECURE RELAY between two short rules: .home-eyebrow.
            Row(Modifier.height(ORB_LABEL), verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.width(36.dp).height(1.dp).background(Tone.wash.copy(alpha = 0.28f)))
                Spacer(Modifier.width(16.dp))
                Text("SECURE RELAY", style = Type.eyebrow.copy(fontSize = 12.sp, letterSpacing = 0.32.em,
                    color = Tone.textMuted), maxLines = 1)
                Spacer(Modifier.width(12.dp))
                Box(Modifier.width(36.dp).height(1.dp).background(Tone.wash.copy(alpha = 0.28f)))
            }
            val tappable = s.feel.orbTap && (mode == Mode.BUSY || mode == Mode.ON || s.canStart)
            // The route globe: from where this phone is to where it goes out -
            // where the traffic actually comes out once it does, else where
            // it is meant to.
            val globe = com.erelay.relay.orb.rememberGlobe()
            val exitCode = homeCountry(s)
            androidx.compose.runtime.SideEffect {
                globe.route(s.realIp?.country ?: "ir", exitCode, s.known)
                globe.feed(s.traffic.downRate, s.traffic.upRate)
            }
            Box(Modifier.size(shown), contentAlignment = Alignment.Center) {
                OrbStage(mode, paceOf(s.traffic), orbPaused,
                    Modifier
                        .requiredSize(full)
                        .graphicsLayer {
                            val k = shown / full
                            scaleX = k
                            scaleY = k
                        },
                    size = full,
                    still = !s.feel.orbMotion, onTap = if (tappable) onAct else null,
                    onHold = if (tappable && mode == Mode.ON) onReconnect else null,
                    globe = globe)
            }
            // Where it comes out and the address it went in by: .home-meta.
            Row(Modifier.height(meta).padding(horizontal = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(status.where, style = Type.body.copy(fontSize = 13.sp,
                    color = if (mode == Mode.FAIL) Tone.fail else Tone.textMuted),
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (status.host.isNotEmpty()) {
                    Spacer(Modifier.width(9.dp))
                    Text(status.host, style = Type.mono.copy(fontSize = 12.sp), maxLines = 1,
                        overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                }
            }
        }
    }
}

/** Up and down, under the orb while traffic moves. */
@Composable
private fun Meter(s: HomeState) {
    AnimatedVisibility(
        visible = s.conn.mode == Mode.ON && s.traffic.live && s.feel.meter,
        // Paced with the orb, which gives up the room it takes.
        enter = fadeIn(tween(700, delayMillis = 150)) +
            expandVertically(tween(900, easing = androidx.compose.animation.core.FastOutSlowInEasing)),
        exit = fadeOut(tween(250)) +
            shrinkVertically(tween(900, easing = androidx.compose.animation.core.FastOutSlowInEasing)),
    ) {
        Flux(s.traffic, Modifier.padding(horizontal = 6.dp, vertical = 6.dp))
    }
}

/** What the line under the orb says, and the address beside it. */
private data class Status(val where: String, val host: String)

private val STAGES = mapOf(
    "finding" to "Finding a way in",
    "racing" to "Looking for a server",
    "asked" to "Looking for a server",
    "checking" to "Checking the server answers",
    "opening" to "Opening the connection",
)

private fun statusOf(s: HomeState): Status {
    val c = s.conn
    return when (c.mode) {
        Mode.OFF -> Status("", "")
        Mode.BUSY -> Status(
            STAGES.entries.firstOrNull { c.note.startsWith(it.key) }?.value ?: "Looking for a server",
            if (c.total > 0) "${c.asked} of ${c.total} asked" else "")
        Mode.ON -> {
            val place = when {
                s.seen != null -> countryName(s.seen.country)
                s.way != Way.PROVIDER -> "Your server"
                else -> countryName(c.exitName.take(2))
            }
            Status(place, c.exitAddress.let { if (it.isNotEmpty() && s.way == Way.PROVIDER) "$it:443" else it })
        }
        Mode.FAIL -> Status("Could not connect", "")
    }
}

/** The ways out, as the desktop's list under the way chip says them. */
private val WAY_NOTE = mapOf(
    Way.PROVIDER to "The provider's own proxy. Every country",
    Way.SERVER to "Your server, through a CDN. Quickest",
    Way.SERVER_EXIT to "Your server, then a provider exit",
)
private val WAY_ICON = mapOf(
    Way.PROVIDER to Glyph.globe,
    Way.SERVER to Glyph.shield,
    Way.SERVER_EXIT to Glyph.route,
)

private const val WAY_NEEDS_TUNNEL = "Set the domain and passwords under Settings → Connection first."

/**
 * The connection card, the desktop's `.home-card`: CONNECTION over the
 * country, which is the exit picker, its flag fading in from the right; the
 * Change chip and the way chip; then the two addresses.
 */
@Composable
private fun ConnCard(s: HomeState, onWay: (Way) -> Unit, onPick: () -> Unit, onCopy: (String) -> Unit,
                     onRelay: () -> Unit) {
    val mode = s.conn.mode
    val shape = RoundedCornerShape(20.dp)
    // Only the ways that can work: a provider needs an account and its
    // servers, your server needs the tunnel set up. Server + exit is the
    // relay chip's, not the list's, and needs both. With one way left in the
    // list there is nothing to choose.
    val provider = s.hasCredentials && s.serverCount > 0
    val ways = Way.entries.filter {
        when (it) {
            Way.PROVIDER -> provider
            Way.SERVER -> com.erelay.relay.data.OWN_SERVER && s.tunnelReady
            Way.SERVER_EXIT -> false
        }
    }
    val wayWorks = s.way in ways || (s.way == Way.SERVER_EXIT && s.tunnelReady && provider)
    LaunchedEffect(ways, wayWorks) {
        if (ways.isNotEmpty() && !wayWorks) onWay(ways.first())
    }
    val single = s.way == Way.SERVER
    val canPick = !single && mode != Mode.BUSY
    Column(
        Modifier
            .fillMaxWidth()
            .padding(top = 10.dp)
            .clip(shape)
            .background(Brush.verticalGradient(listOf(Tone.wash.copy(alpha = 0.045f), Tone.wash.copy(alpha = 0.02f))))
            .border(1.dp, Tone.wash.copy(alpha = 0.09f), shape),
    ) {
        // Relay on: the top of the card - the country it now carries - wears
        // the chip's green line, fading in a beat after the chip lights.
        val top = RoundedCornerShape(20.dp, 20.dp, 0.dp, 0.dp)
        val relayLine by androidx.compose.animation.core.animateFloatAsState(
            if (s.relay == RelayState.ON) 0.85f else 0f, tween(420, delayMillis = 200), label = "relayLine")
        Box(Modifier.fillMaxWidth().press(canPick, top, onClick = onPick)
            .border(1.5.dp, Tone.teal.copy(alpha = relayLine), top)) {
            val code = homeCountry(s)
            if (code.isNotEmpty()) {
                Box(Modifier.matchParentSize()) {
                    Cloth(code, Modifier.align(Alignment.CenterEnd).fillMaxHeight().fillMaxWidth(0.6f), Fade.CARD)
                }
            }
            Column(Modifier.fillMaxWidth().padding(start = 18.dp, end = 18.dp, top = 15.dp, bottom = 14.dp)) {
                Text("CONNECTION", style = Type.eyebrow.copy(fontSize = 11.5.sp, letterSpacing = 0.24.em,
                    color = Tone.textMuted))
                Spacer(Modifier.height(3.dp))
                val name = if (single) "Your server" else s.pickLabel
                AnimatedContent(name, transitionSpec = {
                    fadeIn(tween(Shape.ENTER_MS)) togetherWith fadeOut(tween(Shape.FADE_MS))
                }, label = "name") { n ->
                    androidx.compose.foundation.text.BasicText(n,
                        style = Type.title.copy(fontSize = 29.sp, lineHeight = 34.sp, letterSpacing = (-0.3).sp,
                            color = Tone.text.copy(alpha = if (single) 0.6f else 1f),
                            shadow = androidx.compose.ui.graphics.Shadow(Color.Black.copy(alpha = 0.45f),
                                Offset(0f, 2f), 18f)),
                        maxLines = 1, softWrap = false, autoSize = FitText(29.sp, floor = 17.dp))
                }
                Spacer(Modifier.height(9.dp))
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Chip(Glyph.globe, "Change", trail = Glyph.chevRight, dim = !canPick, onClick = onPick)
                    Spacer(Modifier.width(7.dp))
                    RelayChip(s.relay, enabled = mode != Mode.BUSY, host = s.relayHost, onClick = onRelay)
                    if (ways.size >= 2) {
                        Spacer(Modifier.width(7.dp))
                        WayChip(s.way, ways, enabled = mode != Mode.BUSY, onWay)
                    }
                }
            }
        }
        val ready = s.way == Way.PROVIDER || s.tunnelReady
        AnimatedVisibility(!ready) {
            Text(WAY_NEEDS_TUNNEL, style = Type.small.copy(color = Tone.fail),
                modifier = Modifier.padding(start = 18.dp, end = 18.dp, bottom = 10.dp))
        }
        Addresses(s, onCopy)
    }
}

/** `.home-chip`: a pill with a mark, a word and an arrow. */
@Composable
private fun Chip(
    icon: androidx.compose.ui.graphics.vector.ImageVector, text: String,
    trail: androidx.compose.ui.graphics.vector.ImageVector?, dim: Boolean = false,
    mint: Boolean = false, onClick: () -> Unit,
) {
    val fg = if (mint) Tone.mint else Tone.text
    Row(
        Modifier
            .height(34.dp)
            .press(!dim, CircleShape, sink = true, onClick = onClick)
            .clip(CircleShape)
            .background(if (mint) Tone.mint.copy(alpha = 0.12f) else Color.Black.copy(alpha = 0.45f))
            .border(1.dp, if (mint) Tone.mint.copy(alpha = 0.28f) else Tone.wash.copy(alpha = 0.18f), CircleShape)
            .alpha(if (dim) 0.45f else 1f)
            .padding(horizontal = 13.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(icon, null, Modifier.size(15.dp), tint = fg)
        Spacer(Modifier.width(7.dp))
        Text(text, style = Type.button.copy(fontSize = 14.sp, fontWeight = FontWeight.W700, color = fg), maxLines = 1)
        if (trail != null) {
            Spacer(Modifier.width(6.dp))
            Icon(trail, null, Modifier.size(13.dp), tint = fg)
        }
    }
}

/**
 * The way out: a mint chip in the card's row, and the list it opens - upward,
 * over the orb, since the card sits near the bottom of the screen.
 */
@Composable
private fun WayChip(way: Way, ways: List<Way>, enabled: Boolean, onWay: (Way) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Box {
        Chip(WAY_ICON.getValue(way), way.label, trail = Glyph.chevDown, dim = !enabled, mint = true) { open = !open }
        if (open) {
            androidx.compose.ui.window.Popup(
                popupPositionProvider = remember { AboveAnchor() },
                onDismissRequest = { open = false },
                properties = androidx.compose.ui.window.PopupProperties(focusable = true),
            ) {
                Column(
                    Modifier
                        .widthIn(min = 260.dp, max = 330.dp)
                        .shadow(24.dp, RoundedCornerShape(16.dp))
                        .clip(RoundedCornerShape(16.dp))
                        .background(Tone.surface)
                        .border(1.dp, Tone.wash.copy(alpha = 0.1f), RoundedCornerShape(16.dp))
                        .padding(6.dp),
                ) {
                    for (w in ways) {
                        val on = w == way
                        Row(
                            Modifier.fillMaxWidth()
                                .press(shape = RoundedCornerShape(11.dp)) { open = false; if (!on) onWay(w) }
                                .clip(RoundedCornerShape(11.dp))
                                .background(if (on) Tone.wash.copy(alpha = 0.06f) else Color.Transparent)
                                .padding(horizontal = 12.dp, vertical = 10.dp),
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Icon(WAY_ICON.getValue(w), null, Modifier.size(18.dp),
                                tint = if (on) Tone.mint else Tone.textMuted)
                            Spacer(Modifier.width(12.dp))
                            Column(Modifier.weight(1f)) {
                                Text(w.label, style = Type.rowName.copy(fontSize = 14.sp))
                                Text(WAY_NOTE.getValue(w), style = Type.rowNote.copy(fontSize = 11.5.sp), maxLines = 1,
                                    overflow = TextOverflow.Ellipsis)
                            }
                            if (on) Icon(Glyph.check, null, Modifier.size(16.dp), tint = Tone.mint)
                        }
                    }
                }
            }
        }
    }
}

/** Over the anchor, its left edge near the anchor's, kept inside the window. */
private class AboveAnchor : androidx.compose.ui.window.PopupPositionProvider {
    override fun calculatePosition(
        anchorBounds: androidx.compose.ui.unit.IntRect,
        windowSize: androidx.compose.ui.unit.IntSize,
        layoutDirection: androidx.compose.ui.unit.LayoutDirection,
        popupContentSize: androidx.compose.ui.unit.IntSize,
    ): androidx.compose.ui.unit.IntOffset {
        val margin = 24
        val x = (anchorBounds.left - popupContentSize.width / 3)
            .coerceIn(margin, (windowSize.width - popupContentSize.width - margin).coerceAtLeast(margin))
        val y = (anchorBounds.top - popupContentSize.height - 16).coerceAtLeast(margin)
        return androidx.compose.ui.unit.IntOffset(x, y)
    }
}

/** YOUR ADDRESS → SEEN AS, under a hairline: `.home-addr`. */
@Composable
private fun Addresses(s: HomeState, onCopy: (String) -> Unit) {
    val mode = s.conn.mode
    val on = mode == Mode.ON
    val realIp = when {
        s.realIp != null -> s.realIp.ip
        s.realIpAsked -> "unknown"
        else -> "…"
    }
    val realPlace = when {
        s.realIp != null -> countryName(s.realIp.country).ifEmpty { "could not check" }
        s.realIpAsked -> "could not check"
        else -> "checking…"
    }
    val claimed = if (s.way == Way.PROVIDER) s.conn.exitName.take(2).lowercase() else ""
    val exitIp = when {
        !on -> "—"
        s.seen != null -> s.seen.ip
        s.seenFailed -> "unconfirmed"
        else -> "checking…"
    }
    val exitPlace = when {
        !on -> "not connected"
        s.way != Way.PROVIDER && s.seen == null -> "your server"
        s.seen != null -> countryName(s.seen.country)
        claimed.isNotEmpty() -> "${countryName(claimed)} (checking)"
        else -> "checking…"
    }
    val arrow = when (mode) {
        Mode.BUSY -> Tone.work
        Mode.FAIL -> Tone.fail
        else -> Tone.mint
    }
    Column(Modifier.fillMaxWidth().padding(horizontal = 18.dp)) {
        Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.wash.copy(alpha = 0.08f)))
        Row(Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 14.dp), verticalAlignment = Alignment.CenterVertically) {
            Side(Glyph.port, "YOUR ADDRESS", realIp, realPlace, Tone.text, struck = on,
                Modifier.weight(1f)) { s.realIp?.let { onCopy(it.ip) } }
            Icon(Glyph.wide, null, Modifier.padding(horizontal = 10.dp).width(34.dp).height(16.dp), tint = arrow)
            Side(Glyph.eye, "SEEN AS", exitIp, exitPlace, if (on && s.seen != null) Tone.mint else Tone.textMuted,
                struck = false, Modifier.weight(1f)) { s.seen?.let { onCopy(it.ip) } }
        }
    }
}

@Composable
private fun Side(
    icon: androidx.compose.ui.graphics.vector.ImageVector, cap: String, ip: String, place: String,
    ipColor: Color, struck: Boolean, modifier: Modifier, onCopy: () -> Unit,
) {
    Column(modifier.press(shape = RoundedCornerShape(8.dp), onClick = onCopy)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Icon(icon, null, Modifier.size(14.dp), tint = Tone.textMuted)
            Spacer(Modifier.width(7.dp))
            androidx.compose.foundation.text.BasicText(cap,
                style = Type.eyebrow.copy(fontSize = 10.5.sp, letterSpacing = 0.2.em, color = Tone.textMuted),
                maxLines = 1, softWrap = false, autoSize = FitText(10.5.sp, floor = 8.dp))
        }
        Spacer(Modifier.height(7.dp))
        // An address is no use with its end cut off, and a phone with a large
        // font setting did exactly that. It steps down in size until it fits.
        androidx.compose.foundation.text.BasicText(ip,
            style = Type.ip.copy(fontSize = 15.sp, fontWeight = FontWeight.Normal,
                color = if (struck) Tone.textOff else ipColor,
                textDecoration = if (struck) TextDecoration.LineThrough else null),
            maxLines = 1, softWrap = false, autoSize = FitText(15.sp, floor = 9.dp))
        Spacer(Modifier.height(3.dp))
        Text(place, style = Type.small.copy(fontSize = 12.5.sp, color = Tone.textOff), maxLines = 1,
            overflow = TextOverflow.Ellipsis)
    }
}

/** The line under the button, between two hairlines: `.home-hint`. */
@Composable
private fun Hint(text: String, bad: Boolean) {
    Row(Modifier.fillMaxWidth().padding(top = 12.dp, bottom = 12.dp), verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.Center) {
        if (text.isNotEmpty()) {
            Box(Modifier.width(40.dp).height(1.dp).background(Tone.wash.copy(alpha = 0.08f)))
            Spacer(Modifier.width(12.dp))
        }
        Text(text, textAlign = TextAlign.Center,
            style = Type.small.copy(fontSize = 12.sp, color = if (bad) Tone.fail else Tone.textOff),
            modifier = Modifier.weight(1f, fill = false))
        if (text.isNotEmpty()) {
            Spacer(Modifier.width(12.dp))
            Box(Modifier.width(40.dp).height(1.dp).background(Tone.wash.copy(alpha = 0.08f)))
        }
    }
}

/**
 * The big button, the desktop's `.go`. Before it is pressed, a mint pill with
 * the word in the middle. Pressed, the face goes dark, the word slides to the
 * left and two lights come up on the right where it was - jade when
 * connected, amber and breathing while it tries.
 */
@Composable
private fun GoButton(mode: Mode, enabled: Boolean, onClick: () -> Unit) {
    val loop = rememberInfiniteTransition(label = "go")
    val breathe = loop.animateFloat(1f, 0.35f, infiniteRepeatable(tween(750), RepeatMode.Reverse), label = "breathe")
    val shape = RoundedCornerShape(16.dp)
    val word = when (mode) {
        Mode.BUSY -> "Cancel"
        Mode.ON -> "Disconnect"
        else -> "Connect"
    }
    val off = mode == Mode.OFF || mode == Mode.FAIL
    // The word slides from the middle to the left edge rather than jumping.
    val slide by androidx.compose.animation.core.animateFloatAsState(if (off) 0f else 1f,
        tween(420, easing = Shape.swing), label = "slide")
    val lights by androidx.compose.animation.core.animateFloatAsState(if (off) 0f else 1f,
        tween(520, easing = Shape.swing), label = "lights")
    val dim = if (enabled) 1f else 0.45f
    BoxWithConstraints(
        Modifier
            .padding(top = 12.dp)
            .fillMaxWidth()
            .height(56.dp)
            .alpha(dim)
            .press(enabled, shape, sink = true,
                feel = androidx.compose.ui.hapticfeedback.HapticFeedbackType.Confirm, onClick = onClick)
            .clip(shape)
            .drawBehind {
                when (mode) {
                    Mode.ON -> drawRect(Color(0xFF14201C))
                    Mode.BUSY -> drawRect(Color(0xFF221D0E))
                    else -> {
                        // linear-gradient(110deg, #79f1c4, #4adbad 52%, #4ad7cf)
                        drawRect(Brush.linearGradient(0f to Color(0xFF79F1C4), 0.52f to Color(0xFF4ADBAD),
                            1f to Color(0xFF4AD7CF), start = Offset.Zero, end = Offset(size.width, size.height * 0.36f)))
                        drawRect(Color.White.copy(alpha = 0.45f),
                            size = androidx.compose.ui.geometry.Size(size.width, 1.dp.toPx()))
                    }
                }
                if (lights > 0.01f) {
                    val busy = mode == Mode.BUSY
                    val near = if (busy) Color(0xFFFFE7A3) else Color(0xFFB6FFE9)
                    val far = if (busy) Tone.work else Tone.ok
                    val a = lights * (if (busy) breathe.value else 1f)
                    val cy = size.height / 2
                    val farAt = Offset(size.width - 34.dp.toPx(), cy)
                    val nearAt = Offset(size.width - 62.dp.toPx(), cy)
                    drawCircle(Brush.radialGradient(listOf(far.copy(alpha = 0.85f * a), Color.Transparent),
                        center = farAt, radius = 26.dp.toPx()), radius = 26.dp.toPx(), center = farAt)
                    drawCircle(Brush.radialGradient(listOf(near.copy(alpha = 0.9f * a), Color.Transparent),
                        center = nearAt, radius = 10.dp.toPx()), radius = 10.dp.toPx(), center = nearAt)
                }
            }
            .border(1.dp, when (mode) {
                Mode.ON -> Color(0x664AE5C3)
                Mode.BUSY -> Color(0x52FFCA16)
                else -> Color.Transparent
            }, shape),
        contentAlignment = Alignment.CenterStart,
    ) {
        val wordColor = when (mode) {
            Mode.ON -> Tone.jade2
            Mode.BUSY -> Tone.work
            else -> Color(0xFF08281F)
        }
        val measurer = androidx.compose.ui.text.rememberTextMeasurer()
        val style = Type.button.copy(fontSize = 17.sp, fontWeight = FontWeight.W700, color = wordColor)
        val wordW = with(androidx.compose.ui.platform.LocalDensity.current) {
            measurer.measure(word, style).size.width.toDp()
        }
        val centred = (maxWidth - wordW) / 2
        val x = centred + (20.dp - centred) * slide
        AnimatedContent(word, transitionSpec = {
            fadeIn(tween(Shape.ENTER_MS)) togetherWith fadeOut(tween(Shape.FADE_MS))
        }, label = "goWord", modifier = Modifier.offset(x = x)) { w ->
            Text(w, style = style, maxLines = 1)
        }
    }
}

/**
 * The bell and its panel: the desktop's `#notesOpen`. Every line the home
 * screen has said, newest first; the badge counts the ones not yet seen and
 * goes red when one of those was a failure. Opening it marks them read.
 */
@Composable
private fun Bell(notes: List<com.erelay.relay.data.Note>, seen: Int, onRead: () -> Unit, onClear: () -> Unit) {
    var open by remember { mutableStateOf(false) }
    val unread = (notes.size - seen).coerceAtLeast(0)
    val bad = notes.takeLast(unread).any { it.bad }
    Box {
        BarButton(Glyph.bell, if (unread > 0) "Messages, $unread new" else "Messages", {
            open = !open
            if (open) onRead()
        })
        if (unread > 0) {
            Text(if (unread > 9) "9+" else unread.toString(),
                style = Type.mono.copy(fontSize = 10.sp, fontWeight = FontWeight.W700,
                    color = if (bad) Color.White else Tone.tealInk),
                textAlign = TextAlign.Center,
                modifier = Modifier.align(Alignment.TopEnd).offset(2.dp, 2.dp)
                    .clip(CircleShape).background(if (bad) Tone.fail else Tone.mint).widthIn(min = 18.dp)
                    .padding(horizontal = 5.dp, vertical = 1.dp))
        }
        if (open) {
            val down = with(androidx.compose.ui.platform.LocalDensity.current) { 46.dp.roundToPx() }
            androidx.compose.ui.window.Popup(
                alignment = Alignment.TopEnd,
                offset = androidx.compose.ui.unit.IntOffset(0, down),
                onDismissRequest = { open = false },
                properties = androidx.compose.ui.window.PopupProperties(focusable = true),
            ) {
                MessagesPanel(notes, onClear = { onClear() })
            }
        }
    }
}

@Composable
private fun MessagesPanel(notes: List<com.erelay.relay.data.Note>, onClear: () -> Unit) {
    val shape = RoundedCornerShape(16.dp)
    val clock = remember { java.text.SimpleDateFormat("HH:mm", java.util.Locale.US) }
    Column(
        Modifier
            .width(300.dp)
            .heightIn(max = 380.dp)
            .shadow(18.dp, shape)
            .clip(shape)
            .background(Tone.surface)
            .border(1.dp, Tone.wash.copy(alpha = 0.09f), shape),
    ) {
        Row(Modifier.fillMaxWidth().padding(start = 16.dp, end = 8.dp, top = 8.dp, bottom = 4.dp),
            verticalAlignment = Alignment.CenterVertically) {
            Text("Messages", style = Type.strong.copy(fontSize = 15.sp), modifier = Modifier.weight(1f))
            if (notes.isNotEmpty()) {
                Text("Clear all", style = Type.small.copy(color = Tone.textMuted, fontWeight = FontWeight.W600),
                    modifier = Modifier.clip(RoundedCornerShape(8.dp)).tap(onClick = onClear)
                        .padding(horizontal = 8.dp, vertical = 8.dp))
            } else Spacer(Modifier.height(34.dp))
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.line))
        if (notes.isEmpty()) {
            Text("Nothing to say yet.", style = Type.small.copy(color = Tone.textMuted),
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 18.dp))
        } else {
            Column(Modifier.verticalScroll(rememberScrollState()).padding(vertical = 4.dp)) {
                notes.asReversed().forEach { n ->
                    Row(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 9.dp)) {
                        Box(Modifier.padding(top = 6.dp).size(6.dp).clip(CircleShape)
                            .background(if (n.bad) Tone.fail else Tone.mint.copy(alpha = 0.7f)))
                        Spacer(Modifier.width(10.dp))
                        Text(n.text, style = Type.small.copy(color = Tone.text, lineHeight = 18.sp),
                            modifier = Modifier.weight(1f))
                        Spacer(Modifier.width(10.dp))
                        Text(clock.format(java.util.Date(n.at)), style = Type.mono.copy(fontSize = 11.sp,
                            color = Tone.textOff), modifier = Modifier.padding(top = 1.dp))
                    }
                }
            }
        }
    }
}
