package com.erelay.relay.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.animation.core.LinearEasing
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalHapticFeedback
import androidx.compose.ui.platform.LocalWindowInfo
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.erelay.relay.data.City
import com.erelay.relay.data.Country
import com.erelay.relay.data.Exit
import com.erelay.relay.data.ReachRun
import com.erelay.relay.data.Sort
import com.erelay.relay.data.Source
import com.erelay.relay.ui.theme.Mono
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.launch

/** What the picker needs from the core, as plain values and callbacks. */
class PickerModel(
    val countries: List<Country>,
    val favourites: Set<String>,
    val sort: Sort,
    val picked: String,
    val reach: ReachRun,
    val sources: List<Source>,
    val source: String,
    val exitsIn: suspend (String) -> List<Exit>,
    val onSort: (Sort) -> Unit,
    val onStar: (String) -> Unit,
    val onTest: (String) -> Unit,
    val onCancelTest: () -> Unit,
    val onChoose: (String) -> Unit,
    val onSources: () -> Unit,
    /** Time one exit per country - the button at the top. */
    val onTestAll: () -> Unit = {},
    /** Back from the favourites to everything - the foot of that list. */
    val onShowAll: () -> Unit = {},
    /** The relay is on: Testing servers dials from the server, and says so. */
    val relayOn: Boolean = false,
)

/**
 * A match score for the search box, standing in for fuse.js: the desktop
 * searches name, code and alias with a forgiving threshold. A prefix beats
 * a substring beats letters in order; nothing else matches.
 */
private fun score(c: Country, q: String): Int? {
    if (q.isEmpty()) return 0
    val hay = listOf(c.name.lowercase(), c.code.lowercase()) + c.alias.map { it.lowercase() }
    var best: Int? = null
    for (h in hay) {
        val s = when {
            h == q -> 0
            h.startsWith(q) -> 1
            h.split(' ', '-').any { it.startsWith(q) } -> 2
            h.contains(q) -> 3
            q.length >= 3 && inOrder(h, q) -> 5
            else -> null
        }
        if (s != null && (best == null || s < best)) best = s
    }
    return best
}

private fun inOrder(h: String, q: String): Boolean {
    var i = 0
    for (ch in h) if (i < q.length && ch == q[i]) i++
    return i == q.length
}

/** Starred itself, or one of its cities is: either way it goes to the top. */
private fun Country.starredIn(favourites: Set<String>) =
    code in favourites || cities.any { it.code in favourites }

/**
 * The desktop's order: starred first, then the ones that are not known dead,
 * then by the chosen measure.
 */
private fun ordered(list: List<Country>, sort: Sort, favourites: Set<String>): List<Country> =
    list.sortedWith(
        compareBy<Country>({ !it.starredIn(favourites) }, { it.blocked })
            .then(when (sort) {
                Sort.PING -> compareBy<Country>({ it.ping == null }, { it.ping ?: 0 }, { it.name })
                Sort.LOAD -> compareBy<Country>({ it.lowestLoad == null }, { it.lowestLoad ?: 0 }, { it.name })
                Sort.NAME -> compareBy { it.name }
            }))

/**
 * A narrow row: a small screen, or a large font on an ordinary one - what
 * counts is how much text fits across. The bolt and the star then go down
 * to the badge line, so a name keeps the row's width instead of losing its
 * end to three icons.
 */
private val LocalNarrow = staticCompositionLocalOf { false }

/** The closest two scroll ticks may come: a fling past ten rows is a run of ticks, not a hum. */
private const val TICK_GAP_MS = 45L

/** How a row travels to its new place: quick to leave, soft to settle, no bounce. */
private val LAND_SPRING = androidx.compose.animation.core.spring<androidx.compose.ui.unit.IntOffset>(
    dampingRatio = androidx.compose.animation.core.Spring.DampingRatioNoBouncy,
    stiffness = androidx.compose.animation.core.Spring.StiffnessMediumLow)

@Composable
private fun narrowScreen(): Boolean {
    val density = LocalDensity.current
    val wide = with(density) { LocalWindowInfo.current.containerSize.width.toDp() }
    // Most phones are 360 to 412 wide, and at those the three icons beside
    // the name were already cutting off "2 cities  ·  11 relays".
    return wide.value / density.fontScale < 420f
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun Picker(open: Boolean, m: PickerModel, onClose: () -> Unit) {
    var query by remember { mutableStateOf("") }
    // Bumped by tapping the sort that is already chosen: the way to put
    // times that came in since the list was laid out into their places.
    var resort by remember { mutableStateOf(0) }
    LaunchedEffect(open) {
        if (!open) query = ""
    }

    Sheet(open, "Relay network", "Choose an exit", onClose, scroll = false) {
        val q = query.trim().lowercase()
        // The order is laid out once - on opening, on a new sort or search,
        // and when a test run ends - and not again as single results arrive,
        // so a row never jumps out from under a finger. The end of a run is
        // the exception because it is the answer the run was for, and every
        // move is animated (animateItem). The core refreshes the times before
        // it marks the run over, so this lays out the new ones.
        val order = remember(open, m.sort, m.favourites, q, resort, m.countries.size, m.reach.running) {
            val hits = m.countries.mapNotNull { c -> score(c, q)?.let { c to it } }
            val laid = if (q.isEmpty()) ordered(hits.map { it.first }, m.sort, m.favourites)
                else hits.sortedBy { it.second }.map { it.first }
            laid.map { it.code to (it.tested > 0) }
        }
        val byCode = remember(m.countries) { m.countries.associateBy { it.code } }
        // A Testing servers run in progress: each country that answers comes
        // to the top as it lands and the ones before it step down, the way
        // the pin log took each new server in at its head. The rest keep the
        // order they were in until the run ends and the list sorts itself.
        val landing = m.reach.running && m.reach.code == "quick" && q.isEmpty() &&
            m.reach.landed.isNotEmpty()
        val live = if (landing) {
            val head = m.reach.landed.filter { it in byCode }
            head + order.map { it.first }.filter { it !in m.reach.landed }
        } else null
        val shown = live?.mapNotNull { byCode[it] } ?: order.mapNotNull { (code, _) -> byCode[code] }
        // Ping order is only honest about the countries that were timed; the
        // rest go below, under their own heading, in alphabetical order.
        val split = m.sort == Sort.PING && q.isEmpty() && live == null
        val timed = if (split) order.filter { it.second }.mapNotNull { byCode[it.first] } else shown
        val untimed = if (split) order.filterNot { it.second }.mapNotNull { byCode[it.first] }
            .sortedWith(compareBy<Country>({ !it.starredIn(m.favourites) }, { it.name })) else emptyList()
        val stale = split && untimed.any { it.ping != null }
        val expanded = remember { mutableStateMapOf<String, Boolean>() }
        val list = rememberLazyListState()
        // A light tick as each country passes the top of the list, the way
        // a picker wheel clicks under the thumb. Only while the list is being
        // moved - a finger or a fling, not a re-sort - only with haptics on
        // in Look and feel, and never closer together than a fast fling's
        // rows would make a buzz of it.
        val haptics = LocalHapticFeedback.current
        val buzz = LocalFeel.current.haptics
        LaunchedEffect(list, buzz) {
            if (!buzz) return@LaunchedEffect
            var last = 0L
            snapshotFlow { list.firstVisibleItemIndex }
                .drop(1)
                .collect {
                    val now = android.os.SystemClock.uptimeMillis()
                    if (list.isScrollInProgress && now - last >= TICK_GAP_MS) {
                        last = now
                        haptics.performHapticFeedback(HapticFeedbackType.SegmentFrequentTick)
                    }
                }
        }
        val quick = m.reach.code == "quick"

        Column(Modifier.padding(horizontal = 16.dp)) {
            Search(query) { query = it }
            Spacer(Modifier.height(12.dp))
            // The desktop's row of round tools under the search: the three
            // orders, and Test all at the end of the line.
            var tip by remember { mutableStateOf(false) }
            LaunchedEffect(tip) { if (tip) { kotlinx.coroutines.delay(5000); tip = false } }
            Row(verticalAlignment = Alignment.CenterVertically) {
                SortChip(Glyph.gauge, "Fastest first", m.sort == Sort.PING) {
                    if (m.sort == Sort.PING) resort++ else m.onSort(Sort.PING)
                }
                SortChip(Glyph.layers, "Least loaded first", m.sort == Sort.LOAD) { m.onSort(Sort.LOAD) }
                SortChip(Glyph.az, "A to Z", m.sort == Sort.NAME) { m.onSort(Sort.NAME) }
                Spacer(Modifier.weight(1f))
                TestingPill(m.reach, onRun = { tip = false; m.onTestAll() }, onStop = m.onCancelTest,
                    onHold = { tip = true }, relay = m.relayOn)
            }
            val note = when {
                tip -> "Shows which servers are alive on your line. It signs in to nothing. " +
                    "For the real ping, press the bolt on a country."
                quick && m.reach.running -> stageNote(m.reach)
                stale -> "New times are in. Tap the gauge to put them in order."
                else -> sortNote(m)
            }
            Row(Modifier.padding(top = 4.dp), verticalAlignment = Alignment.CenterVertically) {
                Column(Modifier.weight(1f)) {
                    if (note.isNotEmpty()) Text(note, style = Type.rowNote, maxLines = 2,
                        modifier = Modifier.padding(start = 4.dp, top = 6.dp))
                }
            }
        }

        val narrow = narrowScreen()
        CompositionLocalProvider(LocalNarrow provides narrow) {
        LazyColumn(Modifier.fillMaxWidth().weight(1f), state = list,
            contentPadding = androidx.compose.foundation.layout.PaddingValues(horizontal = 16.dp, vertical = 4.dp)) {
            item(key = "head") {
                // EVERYTHING ▾ and the count: which pool the list is of, the
                // way to the other, and how many places are in it.
                SourceHead(m.sources.firstOrNull { it.key == m.source }?.name ?: "Everything",
                    when {
                        q.isNotEmpty() -> "${shown.size} found"
                        split -> "${timed.size} timed"
                        else -> "${shown.size}"
                    }, m.onSources)
            }
            if (shown.isEmpty()) {
                item(key = "none") {
                    Text("No country matches “$query”.", style = Type.body,
                        modifier = Modifier.fillMaxWidth().padding(24.dp))
                }
            }
            if (split && timed.isEmpty() && untimed.isNotEmpty()) {
                item(key = "none-timed") {
                    Text("Nothing timed yet. Test all puts a time on every country.", style = Type.small,
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 6.dp, vertical = 6.dp))
                }
            }
            // Moved rather than redrawn: a row that changes place slides there,
            // which is what makes a landing or the closing sort readable.
            items(timed, key = { it.code }, contentType = { "country" }) { c ->
                Box(Modifier.animateItem(placementSpec = LAND_SPRING)) { CountryItem(c, m, expanded) }
            }
            if (untimed.isNotEmpty()) {
                item(key = "head-untimed") {
                    Box(Modifier.animateItem(placementSpec = LAND_SPRING)) { Heading("NOT TESTED YET", untimed.size) }
                }
                items(untimed, key = { it.code }, contentType = { "country" }) { c ->
                    Box(Modifier.animateItem(placementSpec = LAND_SPRING)) { CountryItem(c, m, expanded) }
                }
            }
            // The way back out of the favourites. The source chip does switch
            // it, but a list of two with nothing saying the rest is only
            // hidden reads as a list of two.
            if (m.source == "starred" && q.isEmpty()) {
                item(key = "fav-foot") { FavouritesFoot(m.onShowAll) }
            }
            item { Spacer(Modifier.height(24.dp)) }
        }
        }
    }
}

@Composable
private fun FavouritesFoot(onShowAll: () -> Unit) {
    val shape = RoundedCornerShape(14.dp)
    Row(
        Modifier.fillMaxWidth().padding(top = 10.dp)
            .clip(shape)
            .border(1.dp, Tone.control, shape)
            .padding(horizontal = 14.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text("Only your favorites are shown.", style = Type.small, modifier = Modifier.weight(1f))
        Text("Show all locations", style = Type.strong.copy(fontSize = 13.sp, color = Tone.ok),
            modifier = Modifier.press(shape = RoundedCornerShape(8.dp), onClick = onShowAll)
                .padding(horizontal = 6.dp, vertical = 6.dp))
    }
}

@Composable
private fun CountryItem(c: Country, m: PickerModel, expanded: MutableMap<String, Boolean>) {
    val open = expanded[c.code] == true
    CountryCard(
        // Lit when the pick is anywhere inside it - a city or one server in
        // it as much as the country itself - so the list says where you are.
        c, starred = c.code in m.favourites,
        picked = m.picked != "auto" && countryOfPick(m.picked).lowercase() == c.code.lowercase(),
        reach = m.reach.takeIf { it.code == c.code },
        fresh = m.reach.takeIf { it.running && it.code == "quick" }?.landedMs?.get(c.code),
        newest = m.reach.running && m.reach.landed.firstOrNull() == c.code,
        expandable = c.count > 1 || c.cities.size > 1, expanded = open,
        onChoose = { m.onChoose(c.code) },
        onStar = { m.onStar(c.code) },
        onTest = { if (m.reach.running && m.reach.code == c.code) m.onCancelTest() else m.onTest(c.code) },
        onExpand = { expanded[c.code] = !open },
    ) {
        if (c.cities.size > 1) {
            // Starred cities first; the rest keep the order the core gave.
            for (city in c.cities.sortedBy { it.code !in m.favourites }) CityBlock(city, m)
        } else {
            ExitList(c.code, m)
        }
    }
}

@Composable
private fun Heading(text: String, n: Int) {
    Row(Modifier.padding(top = 18.dp, bottom = 8.dp, start = 4.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text, style = Type.eyebrow)
        Spacer(Modifier.width(8.dp))
        Text(n.toString(), style = Type.eyebrow.copy(color = Tone.text))
    }
}

/** What a run is doing now, said by stage: a count that goes back to the start reads as stuck. */
private fun stageNote(r: ReachRun): String = when {
    r.again > 0 -> "Asking ${r.again} that did not answer once more…"
    r.phase == "pinging" -> "Pinging ${r.done} of ${r.total}…"
    r.phase == "checking" -> "Checking ${r.done} of ${r.total}…"
    r.phase == "carrying" -> "Testing upload ${r.done} of ${r.total}…"
    r.login -> "Signing in ${r.done} of ${r.total}…"
    else -> "Handshake ${r.done} of ${r.total}…"
}

private fun sortNote(m: PickerModel): String {
    val tested = m.countries.any { it.tested > 0 }
    return when {
        m.reach.running -> stageNote(m.reach)
        m.reach.said.isNotEmpty() -> m.reach.said
        m.sort == Sort.PING && !tested -> "Nothing tested yet."
        m.sort == Sort.LOAD && m.countries.all { it.lowestLoad == null } ->
            "No load figures in these servers. Get Surfshark's list to have them."
        m.sort == Sort.PING -> "Times are from the last test."
        else -> ""
    }
}

@Composable
private fun Search(value: String, onChange: (String) -> Unit) {
    // The desktop's .rig: a jade light turning slowly round the field's edge,
    // two bright points going round it, and a soft glow spilling out under.
    val turn = rememberInfiniteTransition(label = "rig")
    val angle = turn.animateFloat(0f, 360f, infiniteRepeatable(tween(14000, easing = LinearEasing)), label = "angle")
    val lit by androidx.compose.animation.core.animateFloatAsState(if (value.isEmpty()) 0.7f else 1f,
        tween(900), label = "lit")
    Row(
        Modifier
            .fillMaxWidth()
            .padding(vertical = 6.dp)
            .height(56.dp)
            .drawBehind { rig(angle.value, lit) }
            .clip(RoundedCornerShape(16.dp))
            .padding(start = 18.dp, end = 8.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Icon(Glyph.search, null, Modifier.size(20.dp), tint = Tone.ok)
        Spacer(Modifier.width(12.dp))
        Box(Modifier.weight(1f)) {
            if (value.isEmpty()) Text("Search a country or city", style = Type.body.copy(fontSize = 16.5.sp,
                color = Tone.textOff))
            BasicTextField(value, onChange, singleLine = true,
                textStyle = Type.body.copy(fontSize = 16.sp, color = Tone.text),
                cursorBrush = SolidColor(Tone.ok), modifier = Modifier.fillMaxWidth())
        }
        if (value.isNotEmpty()) IconButton(Glyph.x, "Clear", { onChange("") }, size = 34.dp)
    }
}

/** The search field's light: a halo, a dark-jade face, and two bright points turning round its edge. */
private fun androidx.compose.ui.graphics.drawscope.DrawScope.rig(angle: Float, lit: Float) {
    val r = 16.dp.toPx()
    // The halo: a few widening rings of jade, faint, standing in for the blur.
    for (i in 1..5) {
        val g = i * 2.5f.dp.toPx()
        drawRoundRect(Tone.ok.copy(alpha = 0.035f * lit), topLeft = Offset(-g, -g * 0.8f),
            size = androidx.compose.ui.geometry.Size(size.width + 2 * g, size.height + 1.6f * g),
            cornerRadius = androidx.compose.ui.geometry.CornerRadius(r + g))
    }
    drawRoundRect(Color(0xFF0D1614), cornerRadius = androidx.compose.ui.geometry.CornerRadius(r))
    drawRoundRect(Tone.ok.copy(alpha = 0.06f), cornerRadius = androidx.compose.ui.geometry.CornerRadius(r))
    val c = Offset(size.width / 2, size.height / 2)
    val shader = android.graphics.SweepGradient(c.x, c.y,
        intArrayOf(0x00000000, Tone.jadeDeep.toArgbInt(), 0x00000000, 0x00000000, Tone.ok.toArgbInt(), 0x00000000),
        floatArrayOf(0f, 0.05f, 0.38f, 0.5f, 0.6f, 0.87f))
    shader.setLocalMatrix(android.graphics.Matrix().apply { setRotate(angle, c.x, c.y) })
    drawRoundRect(androidx.compose.ui.graphics.ShaderBrush(shader), alpha = lit,
        cornerRadius = androidx.compose.ui.geometry.CornerRadius(r),
        style = androidx.compose.ui.graphics.drawscope.Stroke(1.5f.dp.toPx()))
    drawRoundRect(Tone.ok.copy(alpha = 0.16f), cornerRadius = androidx.compose.ui.geometry.CornerRadius(r),
        style = androidx.compose.ui.graphics.drawscope.Stroke(1.dp.toPx()))
}

private fun Color.toArgbInt(): Int = android.graphics.Color.argb(
    (alpha * 255).toInt(), (red * 255).toInt(), (green * 255).toInt(), (blue * 255).toInt())

/** An order, as the desktop's round tool: its mark, lit teal when it is the one in force. */
@Composable
private fun SortChip(icon: ImageVector, label: String, on: Boolean, onClick: () -> Unit) {
    Box(
        Modifier
            .padding(end = 8.dp)
            .size(44.dp)
            .press(shape = CircleShape, sink = true,
                feel = androidx.compose.ui.hapticfeedback.HapticFeedbackType.SegmentTick, onClick = onClick)
            .clip(CircleShape)
            .background(if (on) Tone.ok.copy(alpha = 0.13f) else Tone.card)
            .border(1.dp, if (on) Tone.ok.copy(alpha = 0.5f) else Tone.wash.copy(alpha = 0.1f), CircleShape),
        contentAlignment = Alignment.Center,
    ) {
        Icon(icon, label, Modifier.size(18.dp), tint = if (on) Tone.ok else Tone.textMuted)
    }
}

/** EVERYTHING ▾ on the left - the pool, and the way to the other - and the count on the right. */
@Composable
private fun SourceHead(name: String, count: String, onClick: () -> Unit) {
    Row(Modifier.fillMaxWidth().padding(top = 10.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Row(
            Modifier.press(shape = RoundedCornerShape(8.dp), onClick = onClick).padding(horizontal = 4.dp, vertical = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(name.uppercase(), style = Type.cap.copy(fontSize = 12.sp, color = Tone.textOff), maxLines = 1,
                overflow = TextOverflow.Ellipsis, modifier = Modifier.widthIn(max = 220.dp))
            Icon(Glyph.chevDown, null, Modifier.padding(start = 6.dp).size(14.dp), tint = Tone.textOff)
        }
        Spacer(Modifier.weight(1f))
        Text(count, style = Type.cap.copy(fontFamily = com.erelay.relay.ui.theme.Mono, fontSize = 12.sp,
            letterSpacing = 0.sp, color = Tone.textMuted), modifier = Modifier.padding(end = 4.dp))
    }
}

/** A round time, coloured by how good it is. */
private fun pingTone(ms: Int) = when {
    ms < 150 -> Tone.ok
    ms < 300 -> Tone.work
    else -> Tone.fail
}

/**
 * One country as a card: its flag, its name, what is in it (cities, relays,
 * the last time measured), and badges for who runs it and what it offers -
 * the provider's own mark, 10G, P2P. Opening it lays its cities out inside.
 */
@Composable
private fun CountryCard(
    c: Country, starred: Boolean, picked: Boolean, reach: ReachRun?,
    expandable: Boolean, expanded: Boolean,
    onChoose: () -> Unit, onStar: () -> Unit, onTest: () -> Unit, onExpand: () -> Unit,
    /** The time this run has just found for it, while Testing servers runs. */
    fresh: Int? = null,
    /** It is the one that landed last, at the top of the list. */
    newest: Boolean = false,
    inside: @Composable () -> Unit,
) {
    val testing = reach?.running == true
    val shape = RoundedCornerShape(16.dp)
    // The row that has just landed warms in teal and settles, so the eye
    // finds what moved without the list blinking.
    val wash = remember { androidx.compose.animation.core.Animatable(0f) }
    LaunchedEffect(fresh, newest) {
        if (newest && fresh != null) {
            wash.snapTo(1f)
            wash.animateTo(0f, androidx.compose.animation.core.tween(1200))
        }
    }
    val tenG = c.cities.any { (it.gbps ?: 0) >= 10 }
    val p2p = c.cities.any { it.p2p == true }
    // The desktop's row: no box of its own, a hairline under it, and the one
    // that is picked lit in teal.
    Column(
        Modifier
            .fillMaxWidth()
            .padding(vertical = 2.dp)
            .clip(shape)
            .background(if (picked) Tone.ok.copy(alpha = 0.07f) else Color.Transparent)
            .background(Tone.ok.copy(alpha = 0.10f * wash.value))
            .border(1.dp, if (picked) Tone.ok.copy(alpha = 0.5f)
                else Tone.ok.copy(alpha = 0.45f * wash.value), shape)
            .alpha(if (c.blocked && fresh == null) 0.6f else 1f),
    ) {
        Row(
            Modifier.fillMaxWidth().tap(onClick = onChoose).padding(start = 10.dp, end = 0.dp, top = 12.dp, bottom = 12.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Flag(c.code, 42.dp)
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f)) {
                Text(c.name, style = Type.strong.copy(fontSize = 16.5.sp, fontWeight = FontWeight.W700), maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
                Spacer(Modifier.height(2.dp))
                val places = if (c.cities.size > 1) "${c.cities.size} cities"
                    else c.cities.firstOrNull()?.name?.takeIf { it.isNotEmpty() }
                val rest = listOfNotNull(c.code.substringBefore('/').uppercase(), places,
                    "${c.count} relay${if (c.count == 1) "" else "s"}")
                Text(buildAnnotatedString {
                    // What the line leads with when there is news: .row__lead.
                    when {
                        testing -> withStyle(SpanStyle(fontFamily = com.erelay.relay.ui.theme.Sans, color = Tone.work, fontWeight = FontWeight.W700)) {
                            append("Testing ${reach.done}/${reach.total}") }
                        // Just answered in this run: its new time, over
                        // whatever the last run said about it.
                        fresh != null -> withStyle(SpanStyle(fontFamily = com.erelay.relay.ui.theme.Sans, color = pingTone(fresh), fontWeight = FontWeight.W700)) {
                            append("● $fresh ms") }
                        c.blocked -> withStyle(SpanStyle(fontFamily = com.erelay.relay.ui.theme.Sans, color = Tone.fail, fontWeight = FontWeight.W700)) {
                            append("● Blocked") }
                        c.ping != null -> withStyle(SpanStyle(fontFamily = com.erelay.relay.ui.theme.Sans, color = pingTone(c.ping), fontWeight = FontWeight.W700)) {
                            append("● ${c.ping} ms") }
                    }
                    if (length > 0) append("  ")
                    // "11 relays" breaks before the number, never inside it.
                    append(rest.joinToString(" · ") { it.replace(' ', '\u00A0') })
                }, style = Type.mono.copy(fontSize = 12.sp, color = Tone.textOff), maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
                if (tenG || p2p) {
                    Row(Modifier.padding(top = 3.dp)) {
                        if (tenG) Badge("10G", Tone.accent)
                        if (p2p) Badge("P2P", Tone.ok)
                    }
                }
            }
            // Who runs it: the providers' own marks, in a column of their own.
            Column(Modifier.padding(start = 6.dp), verticalArrangement = Arrangement.spacedBy(2.dp),
                horizontalAlignment = Alignment.CenterHorizontally) {
                for ((provider, n) in c.by.toSortedMap()) {
                    if (n > 0) ProviderTag(provider, tested = (c.byTested[provider] ?: 0) > 0,
                        ok = (c.byOk[provider] ?: 0) > 0)
                }
            }
            Bolt(testing, size = 38.dp, onClick = onTest)
            Star(starred, 38.dp, onStar)
            if (expandable) {
                IconButton(if (expanded) Glyph.minus else Glyph.plus, if (expanded) "Hide exits" else "Show exits",
                    onExpand, size = 38.dp, tint = if (expanded) Tone.ok else Tone.textMuted)
            } else {
                Spacer(Modifier.width(38.dp))
            }
        }
        AnimatedVisibility(expanded) {
            Column(Modifier.fillMaxWidth().padding(start = 8.dp, end = 8.dp, bottom = 10.dp)
                .clip(RoundedCornerShape(14.dp)).background(Color.Black.copy(alpha = 0.18f))
                .border(1.dp, Tone.line, RoundedCornerShape(14.dp))) {
                inside()
            }
        }
    }
    if (!picked) Box(Modifier.fillMaxWidth().padding(start = 66.dp).height(1.dp).background(Tone.line))
}

/** A small coloured word: 10G, P2P. */
@Composable
private fun Badge(text: String, color: Color) {
    // The word in its colour and nothing round it, like the provider's mark
    // beside it: a row of three boxed things read as buttons.
    Text(text, style = Type.eyebrow.copy(color = color, fontSize = 10.sp), maxLines = 1, softWrap = false,
        modifier = Modifier.padding(end = 7.dp))
}

@Composable
private fun Star(starred: Boolean, size: Dp, onClick: () -> Unit) =
    IconButton(if (starred) Glyph.starFilled else Glyph.star, if (starred) "Unstar" else "Star", onClick,
        tint = if (starred) Tone.work else Tone.textOff, size = size)

@Composable
private fun Bolt(testing: Boolean, size: Dp = 36.dp, onClick: () -> Unit) {
    // The pulse only exists while a test runs. One per row, always running,
    // redrew every visible row on every frame and made the list stutter.
    if (!testing) {
        IconButton(Glyph.bolt, "Test these exits", onClick, tint = Tone.textOff, size = size)
        return
    }
    val loop = rememberInfiniteTransition(label = "bolt")
    val a = loop.animateFloat(1f, 0.3f, infiniteRepeatable(tween(500), RepeatMode.Reverse), label = "a")
    Box(Modifier.graphicsLayer { alpha = a.value }) {
        IconButton(Glyph.bolt, "Stop testing", onClick, tint = Tone.work, size = size)
    }
}

/** The core's word for why an exit failed, said for a person. */
private fun failReason(why: String): String = when {
    why.isEmpty() -> "It did not answer."
    // Answered the server, signed in, and then carried next to nothing up
    // from there: the line throttles some exits' upload (core carryPass).
    why.startsWith("throttled at your server") ->
        "Your server reaches it, but almost nothing gets through it from there - throttled. Pick another."
    why.startsWith("throttled") -> "It answers, but almost nothing gets through it - throttled. Pick another."
    why.contains("timeout", true) || why.contains("deadline", true) ->
        "It did not answer in time. It may be down, or blocked on this line."
    why.contains("refused", true) -> "It refused the connection."
    why.contains("407") || why.contains("auth", true) -> "It turned the account away."
    else -> why.replaceFirstChar { it.uppercase() }
}

/**
 * Who runs these exits, as the provider's own mark on its own - no capsule
 * round it, as the desktop's row__tag has it. The tint says what the last
 * test found here: the provider's colour untested, green when one answered,
 * amber when none did.
 */
@Composable
fun ProviderTag(provider: String, tested: Boolean = false, ok: Boolean = false) {
    val base = brandColor(provider)
    val c = when {
        !tested -> base
        ok -> Tone.ok
        else -> Tone.work
    }
    Box(
        Modifier.padding(end = 6.dp).size(18.dp),
        contentAlignment = Alignment.Center,
    ) {
        when (provider) {
            "windscribe" -> Icon(Glyph.windscribe, "Windscribe", Modifier.size(17.dp), tint = c)
            "surfshark" -> Icon(Glyph.surfshark, "Surfshark", Modifier.size(17.dp), tint = c)
            "nordvpn" -> Icon(Glyph.nordvpn, "NordVPN", Modifier.size(17.dp), tint = c)
            "firefox" -> Icon(Glyph.firefox, "Firefox VPN", Modifier.size(17.dp), tint = c)
            else -> Text(provider.take(1).uppercase(),
                style = Type.mono.copy(fontSize = 10.sp, color = c, fontWeight = FontWeight.Medium))
        }
    }
}

/**
 * A city inside its country, the desktop's `.row--city`: a dot for how its
 * last test went, the name over its marks and count, its time in the middle
 * of the row, and the same rail the country has - test just this city, star
 * it, open its servers. The test here times this city's servers alone.
 */
@Composable
private fun CityBlock(city: City, m: PickerModel) {
    var open by remember { mutableStateOf(false) }
    val testing = m.reach.running && m.reach.code == city.code
    val starred = city.code in m.favourites
    val picked = m.picked == city.code
    Row(
        Modifier
            .fillMaxWidth()
            .background(if (picked) Tone.ok.copy(alpha = 0.08f) else Color.Transparent)
            .tap { m.onChoose(city.code) }
            .padding(start = 16.dp, end = 2.dp, top = 9.dp, bottom = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(8.dp).clip(CircleShape).background(when {
            city.tested > 0 && city.ok == 0 -> Tone.fail
            city.ping != null -> pingTone(city.ping)
            city.ok > 0 -> Tone.ok
            else -> Tone.wash.copy(alpha = 0.22f)
        }))
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(city.name.ifEmpty { city.code }, style = Type.strong.copy(fontSize = 15.sp,
                    fontWeight = FontWeight.W600), maxLines = 1, overflow = TextOverflow.Ellipsis,
                    modifier = Modifier.weight(1f, fill = false))
                if (city.nick.isNotEmpty()) {
                    Spacer(Modifier.width(6.dp))
                    Text(city.nick, style = Type.small.copy(color = Tone.textOff), maxLines = 1,
                        overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                }
            }
            Spacer(Modifier.height(3.dp))
            Row(verticalAlignment = Alignment.CenterVertically) {
                for ((provider, n) in city.by.toSortedMap()) if (n > 0) ProviderTag(provider)
                if ((city.gbps ?: 0) >= 10) Badge("10G", Tone.accent)
                if (city.p2p == true) Badge("P2P", Tone.ok)
                Text(buildString {
                    append("${city.count} relay${if (city.count == 1) "" else "s"}")
                    if (city.load != null) append(" · ${city.load}%")
                }, style = Type.mono.copy(fontSize = 12.sp, color = Tone.textOff), maxLines = 1,
                    overflow = TextOverflow.Ellipsis)
            }
        }
        // Its time, or how far its own test has got.
        if (testing) {
            Text("${m.reach.done}/${m.reach.total}", style = Type.strong.copy(fontSize = 13.sp, color = Tone.work),
                modifier = Modifier.padding(start = 6.dp, end = 2.dp))
        } else {
            CityPing(city)
        }
        Bolt(testing, size = 38.dp) { if (testing) m.onCancelTest() else m.onTest(city.code) }
        Star(starred, 38.dp) { m.onStar(city.code) }
        val turn by androidx.compose.animation.core.animateFloatAsState(if (open) 180f else 0f, tween(220), label = "chev")
        Box(Modifier.graphicsLayer { rotationZ = turn }) {
            IconButton(Glyph.chevDown, if (open) "Hide servers" else "Show servers", { open = !open }, size = 38.dp,
                tint = if (open) Tone.ok else Tone.textMuted)
        }
    }
    AnimatedVisibility(open) { Column(Modifier.padding(start = 22.dp)) { ExitList(city.code, m) } }
    Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.line))
}

/** A city's best time on the right of its row, or that nothing answered. */
@Composable
private fun CityPing(city: City) {
    val (say, c) = when {
        city.tested > 0 && city.ok == 0 -> "blocked" to Tone.fail
        city.ping != null -> "${city.ping} ms" to pingTone(city.ping)
        else -> return
    }
    Text(say, style = Type.strong.copy(fontSize = 13.sp, color = c), maxLines = 1,
        modifier = Modifier.padding(end = 4.dp))
}

/** The individual exits behind a row, fetched when it opens. */
@Composable
private fun ExitList(code: String, m: PickerModel) {
    var exits by remember(code) { mutableStateOf<List<Exit>?>(null) }
    val scope = rememberCoroutineScope()
    LaunchedEffect(code, m.countries) { scope.launch { exits = m.exitsIn(code) } }
    val got = exits
    when {
        got == null -> Text("Reading…", style = Type.small, modifier = Modifier.padding(16.dp))
        got.isEmpty() -> Text("No exits here.", style = Type.small, modifier = Modifier.padding(16.dp))
        else -> Column {
            for (e in got) ExitRow(e, m.picked == "file:${e.file}") { m.onChoose("file:${e.file}") }
        }
    }
}

@Composable
private fun ExitRow(e: Exit, picked: Boolean, onClick: () -> Unit) {
    Row(
        Modifier
            .fillMaxWidth()
            .background(if (picked) Tone.ok.copy(alpha = 0.07f) else Color.Transparent)
            .tap(onClick = onClick)
            .padding(horizontal = 14.dp, vertical = 9.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        ProviderTag(e.provider, tested = e.ok != null, ok = e.ok == true)
        Spacer(Modifier.width(6.dp))
        // The city is the name; the server's number and address are what
        // tell two exits in it apart.
        val number = serverNumber(e.host.ifEmpty { e.file })
        Column(Modifier.weight(1f)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(e.cityName.ifEmpty { e.host.ifEmpty { e.file } }, style = Type.strong.copy(fontSize = 14.sp),
                    maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f, fill = false))
                if (e.nick.isNotEmpty()) {
                    Spacer(Modifier.width(6.dp))
                    Text(e.nick, style = Type.small.copy(color = Tone.textOff), maxLines = 1,
                        overflow = TextOverflow.Ellipsis)
                }
            }
            Text(listOfNotNull(number ?: e.host.ifEmpty { null }, e.ip.ifEmpty { null }).joinToString(" · "),
                style = Type.mono.copy(color = Tone.textOff), maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        when {
            e.ok == true && e.ms != null -> Pill("${e.ms} ms", color = pingTone(e.ms))
            // A red mark where the time would be; the reason is behind it.
            e.ok == false -> InfoTip(failReason(e.why), icon = Glyph.alert, tint = Tone.fail,
                label = "Why it failed")
        }
    }
}

/** Which pool to connect out of: Everything, or only the starred places. */
@Composable
fun SourceSheet(
    open: Boolean, sources: List<Source>, source: String,
    onPick: (String) -> Unit, onImport: () -> Unit, onClose: () -> Unit,
) {
    Sheet(open, "Where the list comes from", "Servers", onClose) {
        Spacer(Modifier.height(4.dp))
        for (s in sources) {
            Row(
                Modifier
                    .fillMaxWidth()
                    .padding(vertical = 4.dp)
                    .clip(RoundedCornerShape(14.dp))
                    .background(if (s.key == source) Tone.ok.copy(alpha = 0.08f) else Tone.surface)
                    .border(1.dp, if (s.key == source) Tone.ok.copy(alpha = 0.4f) else Tone.divider,
                        RoundedCornerShape(14.dp))
                    .tap { onPick(s.key) }
                    .padding(14.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(s.name, style = Type.strong)
                    Text(s.note, style = Type.small)
                }
                Text(s.count.toString(), style = Type.mono.copy(color = Tone.textMuted))
            }
        }
        if (sources.isEmpty()) Text("Nothing has been read yet.", style = Type.body)
        ButtonRow {
            Btn("Import a folder…", onImport, icon = Glyph.folder)
            InfoTip("A picked folder is copied into the app's own; the copy is what is read.")
        }
    }
}
