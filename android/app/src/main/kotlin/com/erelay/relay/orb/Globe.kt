package com.erelay.relay.orb

import androidx.compose.foundation.Canvas
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.mutableLongStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.withFrameNanos
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import com.erelay.relay.data.Mode
import kotlinx.coroutines.isActive
import kotlin.math.PI
import kotlin.math.acos
import kotlin.math.asin
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.floor
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.max
import kotlin.math.sin
import kotlin.math.sqrt

/*
 * The route globe round the orb: app/ui/netring.js, on a phone.
 *
 * A dotted globe a little larger than the orb, every country the app can
 * reach a node on it, and the connection drawn as what it is - an arc from
 * where you are to where your traffic comes out. Two layers so it has depth:
 * [RouteGlobe] with front = false goes under the orb and draws the far side;
 * front = true goes over it and draws only the few hairlines that cross the
 * near side. The orb's body hides whatever of the far side is behind it.
 *
 *   off   the globe turns slowly; now and then a faint arc between two nodes.
 *   busy  it turns to face the chosen exit; the route draws itself over and
 *         over while probe arcs fan out - looking for a way out.
 *   on    a handshake ring goes out once; the route holds and packets run
 *         down it from the exit, more of them the faster the traffic.
 *   fail  the route breaks in the middle, its halves drawn apart.
 */

private const val TAU = (PI * 2).toFloat()
private const val D = (PI / 180).toFloat()

/** Roughly where each country is, in degrees: where its servers are when that differs much from the middle. */
private val PLACES: Map<String, Pair<Float, Float>> = mapOf(
    "ad" to (42.5f to 1.5f), "ae" to (24f to 54f), "af" to (33f to 66f), "al" to (41f to 20f), "am" to (40.1f to 45f),
    "ar" to (-34f to -64f), "at" to (47.5f to 14.5f), "au" to (-31f to 146f), "az" to (40.4f to 47.7f),
    "ba" to (44f to 17.8f), "bd" to (23.7f to 90.3f), "be" to (50.6f to 4.6f), "bg" to (42.7f to 25.4f), "bh" to (26f to 50.5f),
    "bn" to (4.5f to 114.7f), "bo" to (-16.5f to -64.5f), "br" to (-15f to -48f), "bs" to (24.5f to -77.5f), "bt" to (27.4f to 90.4f),
    "by" to (53.7f to 28f), "bz" to (17.2f to -88.7f), "ca" to (47f to -79f), "ch" to (46.8f to 8.2f), "cl" to (-33.5f to -70.7f),
    "cn" to (35f to 110f), "co" to (4.6f to -74f), "cr" to (9.9f to -84f), "cy" to (35f to 33f), "cz" to (49.8f to 15.5f),
    "de" to (51f to 10f), "dk" to (56f to 10f), "do" to (18.8f to -70.2f), "dz" to (33f to 3f), "ec" to (-1.8f to -78f),
    "ee" to (58.6f to 25f), "eg" to (28f to 31f), "es" to (40.4f to -3.7f), "fi" to (62f to 26f), "fr" to (46.6f to 2.4f),
    "gb" to (53f to -1.5f), "ge" to (42.3f to 43.4f), "gh" to (7.9f to -1f), "gl" to (70f to -42f), "gr" to (39f to 22f), "gt" to (15.7f to -90.2f),
    "hk" to (22.3f to 114.2f), "hn" to (15f to -86.5f), "hr" to (45.1f to 15.2f), "hu" to (47.2f to 19.5f), "id" to (-4f to 113f),
    "ie" to (53.4f to -8f), "il" to (31.5f to 34.9f), "im" to (54.2f to -4.5f), "in" to (21f to 78f), "iq" to (33f to 44f), "ir" to (33f to 53f),
    "is" to (64.5f to -19f), "it" to (42.8f to 12.5f), "jm" to (18.1f to -77.3f), "jo" to (31f to 36.5f), "jp" to (36f to 138f),
    "ke" to (0f to 38f), "kg" to (41.2f to 74.8f), "kh" to (12.6f to 105f), "kr" to (36.5f to 127.8f), "kz" to (48f to 67f),
    "la" to (19.9f to 102.5f), "li" to (47.1f to 9.5f), "lk" to (7.9f to 80.8f), "lt" to (55.2f to 23.9f), "lu" to (49.8f to 6.1f), "lv" to (56.9f to 24.6f),
    "ma" to (31.8f to -7.1f), "mc" to (43.7f to 7.4f), "md" to (47.4f to 28.4f), "me" to (42.7f to 19.4f), "mk" to (41.6f to 21.7f), "mm" to (21.9f to 95.9f),
    "mn" to (46.9f to 103.8f), "mo" to (22.2f to 113.5f), "mt" to (35.9f to 14.4f), "mx" to (21f to -100f), "my" to (3.5f to 102f),
    "ng" to (9.1f to 8.7f), "nl" to (52.1f to 5.3f), "no" to (60.5f to 8.5f), "np" to (28.4f to 84.1f), "nz" to (-40f to 175f),
    "pa" to (8.5f to -80.8f), "pe" to (-10f to -76f), "ph" to (13f to 122f), "pk" to (30.4f to 69.3f), "pl" to (52f to 19.1f),
    "pr" to (18.2f to -66.5f), "pt" to (39.4f to -8.2f), "py" to (-23.4f to -58.4f), "qa" to (25.3f to 51.2f), "ro" to (45.9f to 25f),
    "rs" to (44f to 21f), "ru" to (56f to 40f), "sa" to (24f to 45f), "se" to (60.1f to 16f), "sg" to (1.35f to 103.8f),
    "si" to (46.1f to 14.9f), "sk" to (48.7f to 19.7f), "sv" to (13.8f to -88.9f), "th" to (15.9f to 100.9f), "tn" to (34f to 9.5f),
    "tr" to (39f to 33f), "tw" to (23.7f to 121f), "ua" to (49f to 31f), "us" to (38f to -97f),
    "uy" to (-32.5f to -55.8f), "uz" to (41.4f to 64.6f), "ve" to (7f to -66f), "vn" to (16f to 107f), "za" to (-29f to 25f),
)

private fun unit(lat: Float, lon: Float): FloatArray {
    val c = cos(lat * D)
    return floatArrayOf(c * sin(lon * D), sin(lat * D), c * cos(lon * D))
}

private fun place(code: String): FloatArray? {
    val k = code.lowercase().let { if (it == "uk") "gb" else it }
    return PLACES[k]?.let { unit(it.first, it.second) }
}

/** The shell: a Fibonacci sphere, even everywhere, no poles bunching up. Fewer dots than the desktop's: a smaller stage. */
private val DOTS: List<FloatArray> = run {
    val n = 640
    val g = (PI * (3 - sqrt(5.0))).toFloat()
    List(n) { i ->
        val y = 1 - (i + 0.5f) * 2 / n
        val r = sqrt(1 - y * y)
        val a = i * g
        floatArrayOf(cos(a) * r, y, sin(a) * r)
    }
}

private class Node(val code: String, val v: FloatArray) { var known = false }
private class Flight(val pts: List<FloatArray>, var t: Float, val dur: Float, val hold: Float, val probe: Boolean)
private class Packet(var t: Float, val down: Boolean, val life: Float)

/** A great-circle arc from a to b, lifted off the surface in the middle - higher the further it goes. */
private fun arc(a: FloatArray, b: FloatArray, steps: Int): List<FloatArray> {
    val dot = (a[0] * b[0] + a[1] * b[1] + a[2] * b[2]).coerceIn(-1f, 1f)
    val om = acos(dot)
    val so = sin(om).let { if (it == 0f) 1e-6f else it }
    val lift = 0.05f + 0.16f * om / PI.toFloat()
    return List(steps + 1) { i ->
        val t = i.toFloat() / steps
        val ka = sin((1 - t) * om) / so
        val kb = sin(t * om) / so
        val h = 1 + lift * sin(PI.toFloat() * t)
        floatArrayOf((a[0] * ka + b[0] * kb) * h, (a[1] * ka + b[1] * kb) * h, (a[2] * ka + b[2] * kb) * h)
    }
}

private fun wrap(a: Float): Float = ((a + PI.toFloat()) % TAU + TAU) % TAU - PI.toFloat()
private fun ease(from: Float, to: Float, k: Float) = from + (to - from) * k

/**
 * Everything that moves, advanced once a frame by [step] and drawn twice,
 * once per layer. Kept across recompositions; [route] is cheap to call every
 * time, and rebuilds nothing unless the places changed.
 */
class GlobeState {
    private val nodes = PLACES.keys.map { Node(it, place(it)!!) }
    internal var mode = Mode.OFF
    private var presence = 0f
    private var yaw = -0.6f
    private var pitch = 0.32f
    private var want: Pair<Float, Float>? = null
    private var orbit = 0f
    private var clock = 0f
    private var home = "ir"
    private var exit = ""
    private var routePts: List<FloatArray>? = null
    private var routeA: FloatArray? = null
    private var routeB: FloatArray? = null
    private val packets = ArrayList<Packet>()
    private val flights = ArrayList<Flight>()
    private var downRate = 0L
    private var upRate = 0L
    private var owedDown = 0f
    private var owedUp = 0f
    private var nextFlight = 1.5f
    private var shock = -1f
    private var pulse = 0f
    private var broken = 0f
    private val rnd = java.util.Random()

    fun route(home: String, exit: String, known: Set<String>) {
        val h = home.lowercase().ifEmpty { "ir" }.let { if (it == "uk") "gb" else it }
        val e = exit.lowercase().let { if (it == "uk") "gb" else it }
        if (h != this.home || e != this.exit) {
            this.home = h
            this.exit = e
            val a = place(h)
            val b = place(e)
            if (a != null && b != null && (a[0] != b[0] || a[2] != b[2])) {
                routePts = arc(a, b, 64); routeA = a; routeB = b
                // Facing: the route's middle up and to the left, near the
                // edge, so the arc rises out past the orb instead of across it.
                val m = floatArrayOf(a[0] + b[0], a[1] + b[1], a[2] + b[2])
                val l = hypot(hypot(m[0], m[1]), m[2]).let { if (it == 0f) 1f else it }
                want = (atan2(m[0] / l, m[2] / l) + 0.62f) to (asin(m[1] / l) - 0.52f)
            } else {
                routePts = null; routeA = null; routeB = null; want = null
            }
        }
        val k = known.map { it.lowercase().let { c -> if (c == "uk") "gb" else c } }.toSet()
        for (n in nodes) n.known = n.code in k
    }

    fun setMode(m: Mode) {
        if (m == mode) return
        if (m == Mode.ON) { shock = 0f; pulse = 0f }
        if (m != Mode.ON) { downRate = 0; upRate = 0 }
        if (m != Mode.BUSY) flights.removeAll { it.probe }
        mode = m
    }

    fun feed(down: Long, up: Long) { downRate = down; upRate = up }

    private fun presenceOf(m: Mode) = when (m) { Mode.OFF -> 0.7f; Mode.FAIL -> 0.85f; else -> 1f }

    /** Pose held when motion is off in Settings: settled, nothing in flight. */
    fun still() {
        presence = presenceOf(mode)
        broken = if (mode == Mode.FAIL) 1f else 0f
        want?.let { yaw = it.first; pitch = it.second }
        flights.clear(); packets.clear(); shock = -1f
    }

    fun step(dt: Float) {
        clock += dt
        presence = ease(presence, presenceOf(mode), min(1f, dt * 2.5f))
        broken = ease(broken, if (mode == Mode.FAIL) 1f else 0f, min(1f, dt * 2.2f))
        val w = want
        if (w != null && mode != Mode.OFF) {
            val sway = if (mode == Mode.ON) 0.16f * sin(clock * 0.22f) else 0f
            yaw += wrap(w.first + sway - yaw) * min(1f, dt * 1.6f)
            pitch = ease(pitch, w.second, min(1f, dt * 1.6f))
        } else {
            yaw += (when (mode) { Mode.OFF -> 0.09f; Mode.FAIL -> 0.02f; else -> 0.05f }) * dt
            pitch = ease(pitch, 0.3f, min(1f, dt * 0.8f))
        }
        orbit += (when (mode) { Mode.OFF -> 0.22f; Mode.BUSY -> 1.1f; Mode.ON -> 0.45f; Mode.FAIL -> 0.06f }) * dt

        // Arcs that come and go: chatter while idle, probes while looking.
        nextFlight -= dt
        if (nextFlight <= 0) {
            val known = nodes.filter { it.known }
            val pool = if (known.size > 3) known else nodes
            fun pick() = pool[rnd.nextInt(pool.size)]
            when (mode) {
                Mode.BUSY -> {
                    flights += Flight(arc(place(home) ?: pick().v, pick().v, 40), 0f, 0.55f + rnd.nextFloat() * 0.35f, 0.35f, true)
                    nextFlight = 0.22f + rnd.nextFloat() * 0.2f
                }
                Mode.OFF -> {
                    turn()
                    var a: Node? = null
                    var b: Node? = null
                    repeat(14) {
                        if (a != null && b != null) return@repeat
                        val n = pick()
                        view(n.v, tmp)
                        if (tmp[2] > 0.25f) { if (a == null) a = n else if (n !== a) b = n }
                    }
                    if (a != null && b != null) flights += Flight(arc(a.v, b.v, 40), 0f, 1.3f, 0.35f, false)
                    nextFlight = 2.2f + rnd.nextFloat() * 2.6f
                }
                else -> nextFlight = 1f
            }
        }
        flights.removeAll { f -> f.t += dt / f.dur; f.t >= 1 + f.hold / f.dur + 0.6f }

        if (routePts != null && mode == Mode.ON) {
            owedDown += (if (downRate > 0) perSecond(downRate) else 2f) * dt
            owedUp += (if (upRate > 0) perSecond(upRate) * 0.55f else 0.6f) * dt
            while (owedDown >= 1) { owedDown -= 1; packets += Packet(0f, true, 1.3f + rnd.nextFloat() * 0.4f) }
            while (owedUp >= 1) { owedUp -= 1; packets += Packet(0f, false, 1.7f + rnd.nextFloat() * 0.5f) }
        } else {
            owedDown = 0f; owedUp = 0f
        }
        packets.removeAll { p -> p.t += dt / p.life; p.t >= 1 || routePts == null || mode != Mode.ON }
        if (mode == Mode.ON) pulse = (pulse + dt / 2.2f) % 1f
        if (shock >= 0) { shock += dt / 1.3f; if (shock >= 1) shock = -1f }
    }

    private fun perSecond(bps: Long) = if (bps > 0) min(9f, 0.6f + kotlin.math.log10(1 + bps / 3000f) * 2.1f) else 0f

    // -- drawing -----------------------------------------------------------------

    private var cy = 1f; private var sy = 0f; private var cp = 1f; private var sp = 0f
    private fun turn() { cy = cos(yaw); sy = sin(yaw); cp = cos(pitch); sp = sin(pitch) }
    private val tmp = FloatArray(3)
    private val tmp2 = FloatArray(3)

    /** Globe space to the view: z > 0 is toward the viewer. */
    private fun view(v: FloatArray, out: FloatArray): FloatArray {
        val x = v[0] * cy - v[2] * sy
        val z1 = v[2] * cy + v[0] * sy
        out[0] = x; out[1] = v[1] * cp - z1 * sp; out[2] = z1 * cp + v[1] * sp
        return out
    }

    private var cx = 0f
    private var cyS = 0f
    private fun sx(p: FloatArray, r: Float) = cx + p[0] * r / (1 - 0.11f * p[2])
    private fun sy(p: FloatArray, r: Float) = cyS - p[1] * r / (1 - 0.11f * p[2])

    private fun pointAt(pts: List<FloatArray>, t: Float, out: FloatArray): FloatArray {
        val f = t * (pts.size - 1)
        val i = min(pts.size - 2, floor(f).toInt()).coerceAtLeast(0)
        val k = f - i
        val a = pts[i]; val b = pts[i + 1]
        for (j in 0..2) out[j] = a[j] + (b[j] - a[j]) * k
        return out
    }

    /** A polyline from t0 to t1 of its length; near segments on the front layer, far ones (fainter) behind. */
    private fun DrawScope.path(pts: List<FloatArray>, t0: Float, t1: Float, r: Float, c: Color, alpha: Float, width: Float, front: Boolean) {
        val n = pts.size - 1
        val i0 = max(0, floor(t0 * n).toInt())
        val i1 = min(n, kotlin.math.ceil(t1 * n).toInt())
        for (i in i0 until i1) {
            view(pts[i], tmp); view(pts[i + 1], tmp2)
            val z = (tmp[2] + tmp2[2]) / 2
            if ((z > 0) != front) continue
            drawLine(c.copy(alpha = (alpha * if (z > 0) 1f else 0.42f).coerceIn(0f, 1f)),
                Offset(sx(tmp, r), sy(tmp, r)), Offset(sx(tmp2, r), sy(tmp2, r)), width)
        }
    }

    /**
     * One layer. [colour] is the state's, [ink] the neutral shell's, [me]
     * the home marker's. [body] is the orb's radius: behind it nothing of
     * the far side is drawn, since the orb is in front of it.
     */
    fun draw(scope: DrawScope, front: Boolean, colour: Color, ink: Color, me: Color, body: Float, globe: Float, orbitR: Float, px: Float) =
        with(scope) {
            turn()
            cx = size.width / 2; cyS = size.height / 2
            val r = globe
            val pr = presence
            fun hidden(p: FloatArray): Boolean {
                val dx = sx(p, r) - cx; val dy = sy(p, r) - cyS
                return p[2] < 0 && dx * dx + dy * dy < body * body
            }

            if (!front) {
                // The shell, the equator and a meridian, and the nodes: all behind.
                val s = 1.1f * px
                for (d in DOTS) {
                    view(d, tmp)
                    if (hidden(tmp)) continue
                    val a = (if (tmp[2] > 0) 0.13f + 0.27f * tmp[2] else 0.06f + 0.06f * (1 + tmp[2])) * pr
                    val x = sx(tmp, r); val y = sy(tmp, r)
                    drawRect(ink.copy(alpha = a.coerceIn(0f, 1f)), Offset(x - s / 2, y - s / 2),
                        androidx.compose.ui.geometry.Size(s, s))
                }
                fun line(alpha: Float, fn: (Float) -> FloatArray) {
                    var lx = 0f; var ly = 0f
                    for (i in 0..72) {
                        view(fn(i / 72f * TAU), tmp)
                        val x = sx(tmp, r); val y = sy(tmp, r)
                        if (i > 0 && !hidden(tmp)) {
                            drawLine(colour.copy(alpha = (alpha * pr * if (tmp[2] > 0) 1f else 0.5f).coerceIn(0f, 1f)),
                                Offset(lx, ly), Offset(x, y), 0.8f * px)
                        }
                        lx = x; ly = y
                    }
                }
                line(0.14f) { a -> floatArrayOf(sin(a), 0f, cos(a)) }
                line(0.08f) { a -> floatArrayOf(0f, sin(a), cos(a)) }
                for (n in nodes) {
                    view(n.v, tmp)
                    if (hidden(tmp)) continue
                    val near = if (tmp[2] > 0) 1f else 0.45f
                    drawCircle(
                        if (n.known) colour.copy(alpha = ((0.34f + 0.3f * max(0f, tmp[2])) * near * pr).coerceIn(0f, 1f))
                        else ink.copy(alpha = (0.22f * near * pr).coerceIn(0f, 1f)),
                        radius = (if (n.known) 1.35f else 0.9f) * px, center = Offset(sx(tmp, r), sy(tmp, r)))
                }
            }

            for (f in flights) {
                val head = min(1f, f.t)
                val fade = if (f.t <= 1) 1f else max(0f, 1 - (f.t - 1) / 0.6f)
                val tail = max(0f, head - if (f.probe) 0.45f else 0.7f)
                val c = if (f.probe) colour else ink
                val a = (if (f.probe) 0.5f else 0.3f) * fade * pr
                path(f.pts, if (f.t > 1) min(1f, (f.t - 1) * 1.6f) else tail, head, r, c, a, 0.9f * px, front)
                if (f.t < 1) {
                    view(pointAt(f.pts, head, tmp2), tmp)
                    if ((tmp[2] > 0) == front) drawCircle(c.copy(alpha = (a * 1.6f).coerceIn(0f, 1f)), 1.3f * px, Offset(sx(tmp, r), sy(tmp, r)))
                }
            }

            val pts = routePts
            if (pts != null && mode != Mode.OFF) {
                when (mode) {
                    Mode.BUSY -> {
                        val drawn = (clock * 0.85f) % 1.25f
                        path(pts, 0f, 1f, r, colour, 0.14f * pr, 1f * px, front)
                        path(pts, max(0f, drawn - 0.55f), min(1f, drawn), r, colour, 0.95f * pr, 1.4f * px, front)
                    }
                    Mode.FAIL -> {
                        val g = 0.04f + 0.16f * broken
                        path(pts, 0f, 0.5f - g, r, colour, 0.75f * pr, 1.3f * px, front)
                        path(pts, 0.5f + g, 1f, r, colour, 0.45f * pr, 1.3f * px, front)
                    }
                    else -> path(pts, 0f, 1f, r, colour, 0.5f * pr, 1.2f * px, front)
                }
                for (p in packets) {
                    val pos = if (p.down) 1 - p.t else p.t
                    val len = 0.09f
                    val from = if (p.down) pos else max(0f, pos - len)
                    val to = if (p.down) min(1f, pos + len) else pos
                    val bright = if (p.down) 1f else 0.55f
                    for (k in 0 until 4) {
                        val a0 = from + (to - from) * k / 4; val a1 = from + (to - from) * (k + 1) / 4
                        val kk = if (p.down) (4 - k) / 4f else (k + 1) / 4f
                        path(pts, a0, a1, r, colour, bright * kk * kk * pr, 1.5f * px, front)
                    }
                    view(pointAt(pts, pos, tmp2), tmp)
                    if ((tmp[2] > 0) == front) {
                        drawCircle((if (p.down) Color(0xFFEBFFF8) else colour).copy(alpha = (bright * pr).coerceIn(0f, 1f)),
                            (if (p.down) 1.6f else 1.2f) * px, Offset(sx(tmp, r), sy(tmp, r)))
                    }
                }
                // Where you are, and where it comes out.
                for ((v, isExit) in listOf(routeA!! to false, routeB!! to true)) {
                    view(v, tmp)
                    if ((tmp[2] > 0) != front) continue
                    val near = if (tmp[2] > 0) 1f else 0.45f
                    val at = Offset(sx(tmp, r), sy(tmp, r))
                    if (isExit) {
                        drawCircle(colour.copy(alpha = (0.95f * near * pr).coerceIn(0f, 1f)), 2.4f * px, at)
                        if (mode == Mode.ON) {
                            drawCircle(colour.copy(alpha = ((1 - pulse) * 0.7f * near * pr).coerceIn(0f, 1f)),
                                (2.4f + pulse * 13f) * px, at, style = Stroke(1f * px))
                        }
                    } else {
                        drawCircle(me.copy(alpha = (0.8f * near * pr).coerceIn(0f, 1f)), 3f * px, at, style = Stroke(1.1f * px))
                        drawCircle(me.copy(alpha = (0.8f * near * pr).coerceIn(0f, 1f)), 1f * px, at)
                    }
                }
            }

            // The orbit: a ring nearly edge-on and rolled off the level, its far
            // half behind the orb and its near half across it, three satellites
            // trailing light. Faster while looking, slow when settled.
            val roll = -0.32f; val inc = 0.27f
            val cr = cos(roll); val srl = sin(roll)
            fun at(th: Float, out: FloatArray): Float {
                val x = cos(th); val yy = sin(th) * inc
                out[0] = cx + (x * cr - yy * srl) * orbitR
                out[1] = cyS - (x * srl + yy * cr) * orbitR
                return sin(th)
            }
            val a = FloatArray(2); val b = FloatArray(2)
            for (i in 0 until 96) {
                val z = (at(i / 96f * TAU, a) + at((i + 1) / 96f * TAU, b)) / 2
                if ((z > 0) != front) continue
                drawLine(colour.copy(alpha = ((if (z > 0) 0.26f else 0.12f) * pr).coerceIn(0f, 1f)),
                    Offset(a[0], a[1]), Offset(b[0], b[1]), 0.9f * px)
            }
            for (s in 0 until 3) {
                val th = orbit + s * TAU / 3 + if (s == 1) 0.4f else 0f
                val n = 14
                for (k in 0 until n) {
                    val t0 = th - 0.7f * (1 - k.toFloat() / n); val t1 = th - 0.7f * (1 - (k + 1).toFloat() / n)
                    val z = (at(t0, a) + at(t1, b)) / 2
                    if ((z > 0) != front) continue
                    val q = (k + 1).toFloat() / n
                    drawLine(colour.copy(alpha = (q * q * 0.75f * pr * if (z > 0) 1f else 0.5f).coerceIn(0f, 1f)),
                        Offset(a[0], a[1]), Offset(b[0], b[1]), 1.4f * px)
                }
                val z = at(th, a)
                if ((z > 0) == front) {
                    drawCircle(colour.copy(alpha = ((if (z > 0) 1f else 0.5f) * pr).coerceIn(0f, 1f)),
                        (if (s == 0) 2.2f else 1.6f) * px, Offset(a[0], a[1]))
                }
            }

            // The handshake: once, as it connects - a ring leaving the orb.
            if (!front && shock >= 0) {
                val e = 1 - (1 - shock) * (1 - shock) * (1 - shock)
                drawCircle(colour.copy(alpha = ((1 - shock) * 0.55f * pr).coerceIn(0f, 1f)),
                    body + (globe * 1.08f - body) * e, Offset(cx, cyS), style = Stroke(1.2f * px))
            }
        }
}

@Composable
fun rememberGlobe(): GlobeState = remember { GlobeState() }

/**
 * Drives [g] once a frame while shown and moving, and returns a counter that
 * changes every frame. Handed on as a State and read only while drawing, so a
 * frame redraws the two layers and recomposes nothing.
 */
@Composable
fun globeClock(g: GlobeState, still: Boolean, paused: Boolean): androidx.compose.runtime.State<Long> {
    val tick = remember { mutableLongStateOf(0L) }
    LaunchedEffect(g, still, paused) {
        if (still) { g.still(); tick.longValue++; return@LaunchedEffect }
        if (paused) return@LaunchedEffect
        var last = 0L
        while (isActive) {
            withFrameNanos { now ->
                val dt = if (last == 0L) 0.016f else min(0.05f, (now - last) / 1e9f)
                last = now
                g.step(dt)
                tick.longValue = now
            }
        }
    }
    return tick
}

/** One layer of the globe, the size of the orb's stage. */
@Composable
fun RouteGlobe(
    g: GlobeState, tick: androidx.compose.runtime.State<Long>, front: Boolean, colour: Color, ink: Color, me: Color,
    modifier: Modifier = Modifier,
) {
    Canvas(modifier) {
        // Read so that each new frame of the globe redraws this layer.
        if (tick.value < 0) return@Canvas
        val w = size.width
        // Fractions of the stage: the orb's body is about 0.3 of it across
        // the middle, the globe a clear band of shell round that, and the
        // orbit a little past the globe.
        g.draw(this, front, colour, ink, me,
            body = w * 0.31f, globe = w * 0.45f, orbitR = w * 0.5f, px = w / 300f)
    }
}
