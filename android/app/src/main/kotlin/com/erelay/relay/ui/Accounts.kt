package com.erelay.relay.ui

import android.graphics.BitmapFactory
import android.util.Base64
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.gestures.detectDragGestures
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.requiredSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Icon
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.hapticfeedback.HapticFeedbackType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.unit.IntOffset
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.erelay.relay.data.Captcha
import com.erelay.relay.data.Said
import com.erelay.relay.ui.theme.Shape
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.launch
import kotlin.math.roundToInt

private enum class Who(val key: String, val label: String) {
    SURFSHARK("surfshark", "Surfshark"),
    WINDSCRIBE("windscribe", "Windscribe"),
    NORDVPN("nordvpn", "NordVPN"),
    FIREFOX("firefox", "Firefox VPN")
}

/**
 * Adding an account. Surfshark is a service username and password, checked
 * by the exits themselves, so it is two writes. Windscribe is a login behind
 * a puzzle: this fetches the puzzle and [Captcha] finishes it.
 *
 * As many accounts per provider as you like, as on the desktop: a second one
 * is put in use and the first kept, to switch back to or to be tried next
 * when this one is turned away. The same username again updates the one
 * already there rather than adding a twin.
 *
 * [provider] is "" from the list's own Add account: then the sheet asks which.
 */
@Composable
fun AddAccount(
    open: Boolean,
    provider: String,
    onClose: () -> Unit,
    addSurfshark: suspend (String, String, String) -> Said,
    /** A token, and the puzzle - or a null puzzle when Windscribe asked for none. */
    beginWindscribe: suspend (String, String, String) -> Pair<Said, Pair<String, Captcha?>?>,
    /** The same, again, for a sign-in that is waiting for its two-factor code. */
    restartWindscribe: suspend () -> Pair<Said, Pair<String, Captcha?>?>,
    cancelWindscribe: () -> Unit,
    finishWindscribe: suspend (String, String, List<Int>, List<Int>, String) -> Said,
    /**
     * NordVPN signs in on its own page, so this closes the sheet and opens a
     * window for it rather than taking a password here. The sign-in finishes
     * in that window.
     */
    onNordLogin: () -> Unit,
    /** The same for Firefox VPN: Mozilla's own page, in a window. */
    onFirefoxLogin: () -> Unit,
    /** The line to show, and which provider the new account is for. */
    onDone: (String, String) -> Unit,
    /** Accounts already kept per provider, for the list's pills. */
    counts: Map<String, Int> = emptyMap(),
) {
    var who by remember { mutableStateOf(Who.SURFSHARK) }
    var user by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    var twoFa by remember { mutableStateOf("") }
    var label by remember { mutableStateOf("") }
    var said by remember { mutableStateOf<Said?>(null) }
    var busy by remember { mutableStateOf(false) }
    var puzzle by remember { mutableStateOf<Pair<String, Captcha>?>(null) }
    // Windscribe answered that this account has two-factor on: the name and
    // password are held by the core, and Continue starts again with the code.
    var need2fa by remember { mutableStateOf(false) }
    val scope = rememberCoroutineScope()

    fun drop2fa() {
        if (need2fa) { need2fa = false; cancelWindscribe() }
    }

    // From the list's Add account nothing is chosen yet: the three companies
    // come first, as the desktop's Add account screen lists them, and the
    // form for the one tapped after.
    var chosen by remember { mutableStateOf(provider.isNotEmpty()) }
    LaunchedEffect(open, provider) {
        if (open) {
            who = Who.entries.firstOrNull { it.key == provider } ?: Who.SURFSHARK
            chosen = provider.isNotEmpty()
        }
    }
    LaunchedEffect(open) {
        if (!open) {
            drop2fa()
            user = ""; password = ""; twoFa = ""; label = ""; said = null; busy = false; puzzle = null
        }
    }

    /** The login itself; [solution] is "" when no puzzle was asked. */
    suspend fun finish(token: String, solution: String, xs: List<Int>, ys: List<Int>) {
        val r = finishWindscribe(token, solution, xs, ys, twoFa.trim())
        puzzle = null
        busy = false
        when {
            r.ok -> {
                need2fa = false
                onDone(r.text.ifEmpty { "Signed in to Windscribe. Now get its servers." },
                    Who.WINDSCRIBE.key)
            }
            // The password was right; a code is what is missing, or the one
            // sent had rolled over. Asked for, and Continue goes on with it.
            r.code == com.erelay.relay.data.WS_NEED_2FA ||
                r.code == com.erelay.relay.data.WS_BAD_2FA -> {
                need2fa = true
                twoFa = ""
                said = Said(false, r.text)
            }
            else -> { need2fa = false; said = r }
        }
    }

    /** Half one answered: draw the puzzle, or - with none asked - log in. */
    suspend fun begun(r: Said, got: Pair<String, Captcha?>?) {
        if (!r.ok || got == null) {
            busy = false
            if (need2fa) need2fa = false
            said = r
            return
        }
        val (token, captcha) = got
        if (captcha != null) puzzle = token to captcha
        else finish(token, "", emptyList(), emptyList())
    }

    // Opened from a provider's page it is for that provider, with nothing to
    // switch; opened from the list's Add account it asks which first.
    Sheet(open, "Accounts", if (!chosen) "Add an account" else "Add a ${who.label} account", onClose) {
        Spacer(Modifier.height(4.dp))
        if (!chosen) {
            SetCap("What to add")
            SetGroup {
                Who.entries.forEachIndexed { i, w ->
                    if (i > 0) RowLine()
                    PickRow(w, counts[w.key] ?: 0) { drop2fa(); who = w; said = null; chosen = true }
                }
            }
            return@Sheet
        }
        if (provider.isEmpty()) {
            // Back to the three, for somebody who tapped the wrong one.
            Row(
                Modifier.padding(bottom = 8.dp).clip(RoundedCornerShape(8.dp))
                    .then(if (busy) Modifier else Modifier.press(shape = RoundedCornerShape(8.dp)) {
                        drop2fa(); said = null; chosen = false
                    })
                    .padding(horizontal = 4.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Glyph.chevLeft, null, Modifier.size(16.dp), tint = Tone.textMuted)
                Spacer(Modifier.width(4.dp))
                Text("Another provider", style = Type.small.copy(color = Tone.textMuted))
            }
        }
        ProviderHero(who)

        if (who == Who.NORDVPN || who == Who.FIREFOX) {
            // These take no password here: they sign in on their own page, in
            // a window that opens next. This app only reads what it comes
            // back with - the password never passes through Relay.
            val name = who.label
            Spacer(Modifier.height(18.dp))
            Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                    .background(Tone.control.copy(alpha = 0.6f))
                    .padding(horizontal = 12.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Glyph.shield, null, Modifier.size(16.dp), tint = brandColor(who.key))
                Spacer(Modifier.width(10.dp))
                Text(if (who == Who.FIREFOX)
                    "A Mozilla window opens next. Sign in to your Firefox account there; it closes " +
                        "by itself. Your password never passes through Relay."
                else "A NordVPN window opens next. Sign in there, then tap Done. " +
                    "Your password never passes through Relay.", style = Type.small)
            }
            Spacer(Modifier.height(16.dp))
            Btn("Sign in with $name", { if (who == Who.FIREFOX) onFirefoxLogin() else onNordLogin() },
                modifier = Modifier.fillMaxWidth().height(52.dp), strong = true, icon = Glyph.user)
            Box(
                Modifier.fillMaxWidth().padding(top = 6.dp).height(44.dp)
                    .press(shape = RoundedCornerShape(12.dp)) { onClose() },
                contentAlignment = Alignment.Center,
            ) { Text("Cancel", style = Type.rowName.copy(color = Tone.textMuted)) }
            said?.let { SaidLine(it.text, bad = !it.ok) }
        } else {

        Spacer(Modifier.height(18.dp))
        Eyebrow(if (who == Who.SURFSHARK) "Service username" else "Username")
        // Another name or password is another sign-in: one held for its code
        // is let go rather than finished under the wrong name.
        Field(user, { user = it; drop2fa() }, if (who == Who.SURFSHARK) "From the manual-setup page" else "Your Windscribe username")
        Spacer(Modifier.height(12.dp))
        Eyebrow("Password")
        Field(password, { password = it; drop2fa() }, "Password", secret = true)
        if (who == Who.WINDSCRIBE) {
            Spacer(Modifier.height(12.dp))
            Eyebrow("Two-factor code", hint = if (need2fa) "needed for this account" else "optional")
            Field(twoFa, { twoFa = it }, if (need2fa) "From your authenticator app" else "Only if it is on",
                keyboard = androidx.compose.ui.text.input.KeyboardType.Number)
        }
        Spacer(Modifier.height(12.dp))
        Eyebrow("Name", hint = "optional")
        Field(label, { label = it }, "The username, if you leave this")

        Spacer(Modifier.height(14.dp))
        // Where it goes, said before it is typed rather than after.
        Row(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Tone.control.copy(alpha = 0.6f))
                .padding(horizontal = 12.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Icon(Glyph.key, null, Modifier.size(16.dp), tint = Tone.ok)
            Spacer(Modifier.width(10.dp))
            Text("Kept on this phone, encrypted with a key the Android keystore holds. " +
                "Sent only to ${who.label}.", style = Type.small)
        }

        Spacer(Modifier.height(16.dp))
        Btn(
            when {
                busy -> "Working…"
                need2fa -> "Continue with the code"
                else -> "Save account"
            },
            {
                if (who == Who.WINDSCRIBE && need2fa && twoFa.isBlank()) {
                    said = Said(false, "Type the code from your authenticator app.")
                    return@Btn
                }
                busy = true
                said = null
                scope.launch {
                    if (who == Who.SURFSHARK) {
                        val r = addSurfshark(label, user, password)
                        busy = false
                        if (r.ok) onDone("Surfshark account saved. Now get its servers.", who.key) else said = r
                    } else if (need2fa) {
                        val (r, got) = restartWindscribe()
                        begun(r, got)
                    } else {
                        val (r, got) = beginWindscribe(label, user, password)
                        begun(r, got)
                    }
                }
            },
            modifier = Modifier.fillMaxWidth().height(52.dp), strong = true,
            enabled = !busy && user.isNotBlank() && password.isNotEmpty(),
            icon = Glyph.check,
        )
        // The desktop's quiet Cancel under the button.
        Box(
            Modifier.fillMaxWidth().padding(top = 6.dp).height(44.dp)
                .press(shape = RoundedCornerShape(12.dp)) { drop2fa(); onClose() },
            contentAlignment = Alignment.Center,
        ) { Text("Cancel", style = Type.rowName.copy(color = Tone.textMuted)) }
        said?.let { SaidLine(it.text, bad = !it.ok) }
        }
    }

    CaptchaSheet(
        puzzle = puzzle,
        // The code rides on the same request as the answer, so it is typed
        // beside the puzzle - seconds before the piece is let go, where one
        // typed on the form may roll over while the puzzle is being solved.
        askCode = need2fa || twoFa.isNotBlank(),
        code = twoFa,
        onCode = { twoFa = it },
        onClose = {
            puzzle = null
            busy = false
            said = Said(false, "Sign-in stopped. Nothing was sent.")
        },
        submit = { solution, xs, ys ->
            finish(puzzle?.first.orEmpty(), solution, xs, ys)
        },
    )
}

/**
 * One company in Add account's list - the desktop's #addProv row: its tile,
 * its name, which login it wants, how many accounts it already has, and its
 * mark again, large, turned a little and running off the right edge.
 */
@Composable
private fun PickRow(w: Who, count: Int, onPick: () -> Unit) {
    val brand = brandColor(w.key)
    val note = when (w) {
        Who.SURFSHARK -> "service login from the manual-setup page"
        Who.WINDSCRIBE -> "your login, then a short puzzle once"
        Who.NORDVPN -> "your login, on NordVPN's own page"
        Who.FIREFOX -> "your Firefox account, on Mozilla's own page"
    }
    Box(
        Modifier.fillMaxWidth().heightIn(min = 84.dp)
            .clip(RoundedCornerShape(0.dp))
            .press(onClick = onPick),
    ) {
        // Drawn under the row without being measured with it: the row is as
        // tall as its words, and the mark runs past it and is cut.
        Box(Modifier.matchParentSize(), contentAlignment = Alignment.CenterEnd) {
            Icon(brandMark(w.key), null,
                Modifier.offset(x = 34.dp).requiredSize(124.dp).rotate(-9f),
                tint = brand.copy(alpha = 0.08f))
        }
        Row(
            Modifier.fillMaxWidth().padding(start = 14.dp, end = 12.dp, top = 15.dp, bottom = 15.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            BrandTile(w.key, 54.dp)
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f)) {
                Text(w.label, style = Type.rowName.copy(fontSize = 16.sp,
                    fontWeight = androidx.compose.ui.text.font.FontWeight.W600))
                Text(note, style = Type.small, maxLines = 2,
                    overflow = androidx.compose.ui.text.style.TextOverflow.Ellipsis,
                    modifier = Modifier.padding(top = 2.dp))
            }
            Spacer(Modifier.width(10.dp))
            Text(
                if (count == 0) "none" else "$count account${if (count == 1) "" else "s"}",
                style = Type.small.copy(fontSize = 12.sp,
                    color = if (count > 0) brand else Tone.textMuted),
                modifier = Modifier.clip(CircleShape)
                    .background(if (count > 0) brand.copy(alpha = 0.13f) else Tone.control)
                    .padding(horizontal = 10.dp, vertical = 4.dp),
            )
            Spacer(Modifier.width(6.dp))
            Icon(Glyph.chevRight, null, Modifier.size(16.dp), tint = Tone.textOff)
        }
    }
}

/** A field's caption: small capitals over it, and a quiet word for optional. */
@Composable
private fun Eyebrow(text: String, hint: String? = null) {
    Row(Modifier.padding(start = 2.dp, bottom = 6.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(text.uppercase(), style = Type.eyebrow.copy(color = Tone.textMuted))
        if (hint != null) {
            Spacer(Modifier.width(6.dp))
            Text(hint, style = Type.small.copy(color = Tone.textOff, fontSize = 11.sp))
        }
    }
}

/**
 * The chosen provider, large: its mark in a lit tile, its name, and the one
 * thing worth knowing before typing - which login it wants.
 */
@Composable
private fun ProviderHero(w: Who) {
    val brand = brandColor(w.key)
    val blurb = when (w) {
        Who.SURFSHARK -> "The service login from Surfshark's manual-setup page, not your email."
        Who.WINDSCRIBE -> "Your Windscribe login. A short puzzle comes next, asked once."
        Who.NORDVPN -> "Sign in on NordVPN's own page, in a window that opens next."
        Who.FIREFOX -> "Sign in to your Firefox account on Mozilla's own page, in a window that opens next."
    }
    val tip = when (w) {
        Who.SURFSHARK -> "The service username and password from Surfshark's manual-setup page - not " +
            "the email you log in with. They change when you reset them there."
        Who.WINDSCRIBE -> "Your Windscribe username and password. Windscribe asks you to solve a " +
            "puzzle; the sign-in is tried once, and never again behind your back."
        Who.NORDVPN -> "NordVPN only lets its own apps take an email and password, so you sign in " +
            "on its page in a window. Relay reads the token that comes back, never your password."
        Who.FIREFOX -> "Mozilla's sign-in is a web page - password, captcha and any emailed code " +
            "go into it and no further. Relay reads the account it leaves behind, never your password."
    }
    val shape = RoundedCornerShape(Shape.card)
    Row(
        Modifier
            .fillMaxWidth()
            .clip(shape)
            .background(Tone.surface.copy(alpha = 0.72f))
            .background(Brush.linearGradient(listOf(brand.copy(alpha = 0.16f), Color.Transparent)))
            .border(1.dp, brand.copy(alpha = 0.28f), shape)
            .padding(16.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        BrandTile(w.key, 56.dp)
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f)) {
            Text("Connect ${w.label}", style = Type.strong.copy(fontSize = 17.sp))
            Text(blurb, style = Type.small, modifier = Modifier.padding(top = 2.dp))
        }
        InfoTip(tip)
    }
}

private const val TRAIL_MAX = 50

private fun decode(b64: String): ImageBitmap? = try {
    val raw = Base64.decode(b64, Base64.DEFAULT)
    BitmapFactory.decodeByteArray(raw, 0, raw.size)?.asImageBitmap()
} catch (e: Exception) {
    null
}

/**
 * Windscribe's slider puzzle: drag the piece into the gap and let go.
 *
 * What is sent is the desktop's: x is the *piece's* position, clamped, in
 * drawn units; y is measured from the top of the picture; the answer is the
 * piece's position converted back into the picture's own pixels, which is
 * the space the puzzle was cut in. Releasing sends it, once.
 */
@Composable
private fun CaptchaSheet(
    puzzle: Pair<String, Captcha>?,
    /** Whether the account wants a two-factor code with the answer. */
    askCode: Boolean,
    code: String,
    onCode: (String) -> Unit,
    onClose: () -> Unit,
    submit: suspend (String, List<Int>, List<Int>) -> Unit,
) {
    val captcha = puzzle?.second
    var sending by remember(puzzle) { mutableStateOf(false) }
    var answer by remember(puzzle) { mutableStateOf("") }
    // Let go without the code: nothing is sent, so the token is still good.
    var noCode by remember(puzzle) { mutableStateOf(false) }
    val scope = rememberCoroutineScope()
    // Shown from when the sheet opens, not from when a code is first typed -
    // otherwise typing into it would make it appear.
    val showCode = remember(puzzle) { askCode }
    // Read through this, not as `code`: the drag handler is built once per
    // puzzle, and would otherwise see the code as it was when the sheet opened.
    val codeNow by rememberUpdatedState(code)

    Sheet(captcha != null, "Windscribe", "Prove you are there", onClose) {
        if (captcha == null) return@Sheet
        Spacer(Modifier.height(6.dp))
        if (showCode) {
            Eyebrow("Two-factor code")
            Field(code, { onCode(it); noCode = false }, "From your authenticator app",
                keyboard = androidx.compose.ui.text.input.KeyboardType.Number)
            if (noCode) SaidLine("Type the code first, then try the puzzle again.", bad = true)
            Spacer(Modifier.height(12.dp))
        }
        if (captcha.kind == "ascii") {
            Text("Type what the drawing says.", style = Type.small)
            Spacer(Modifier.height(10.dp))
            Text(captcha.art, style = Type.mono.copy(fontFamily = FontFamily.Monospace, fontSize = 7.sp,
                lineHeight = 8.sp, color = Tone.text),
                modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
                    .clip(RoundedCornerShape(12.dp)).background(Tone.bg).padding(10.dp))
            Spacer(Modifier.height(10.dp))
            Field(answer, { answer = it }, "Answer")
            ButtonRow {
                Btn(if (sending) "Checking…" else "Send", {
                    if (showCode && codeNow.isBlank()) { noCode = true; return@Btn }
                    sending = true
                    scope.launch { submit(answer.trim(), emptyList(), emptyList()) }
                }, strong = true, enabled = !sending && answer.isNotBlank())
            }
            return@Sheet
        }

        Text(if (sending) "Checking…" else "Drag the piece into the gap, then let go.", style = Type.small)
        Spacer(Modifier.height(12.dp))
        val bg = remember(captcha) { decode(captcha.background) }
        val piece = remember(captcha) { decode(captcha.slider) }
        if (bg == null || piece == null) {
            SaidLine("The puzzle did not come through. Close this and try again.", bad = true)
            return@Sheet
        }

        val density = LocalDensity.current
        var left by remember(puzzle) { mutableFloatStateOf(0f) }
        val xs = remember(puzzle) { mutableStateListOf<Int>() }
        val ys = remember(puzzle) { mutableStateListOf<Int>() }

        BoxWithConstraints(Modifier.fillMaxWidth()) {
            val drawn = with(density) { maxWidth.toPx() }
            val scale = drawn / bg.width
            val pieceW = piece.width * scale
            val span = (drawn - pieceW).coerceAtLeast(0f)
            val stageH = with(density) { (bg.height * scale).toDp() }

            fun drag(change: androidx.compose.ui.geometry.Offset, dx: Float) {
                left = (left + dx).coerceIn(0f, span)
                xs += with(density) { left.toDp().value.roundToInt() }
                ys += with(density) { change.y.toDp().value.roundToInt() }
                while (xs.size > TRAIL_MAX) { xs.removeAt(0); ys.removeAt(0) }
            }
            fun release() {
                if (sending) return
                if (showCode && codeNow.isBlank()) {
                    noCode = true
                    left = 0f
                    return
                }
                sending = true
                val solution = (left / scale).roundToInt().toString()
                scope.launch { submit(solution, xs.toList(), ys.toList()) }
            }

            Column {
                Box(
                    Modifier
                        .fillMaxWidth()
                        .height(stageH)
                        .clip(RoundedCornerShape(10.dp))
                        .pointerInput(puzzle) {
                            detectDragGestures(
                                onDragStart = { xs.clear(); ys.clear() },
                                onDragEnd = { release() },
                                onDragCancel = { release() },
                            ) { change, amount -> if (!sending) drag(change.position, amount.x) }
                        },
                ) {
                    Image(bg, null, Modifier.fillMaxWidth().height(stageH), contentScale = ContentScale.FillWidth)
                    Image(piece, null,
                        Modifier
                            .offset { IntOffset(left.roundToInt(), (captcha.top * scale).roundToInt()) }
                            .width(with(density) { pieceW.toDp() })
                            .height(with(density) { (piece.height * scale).toDp() }),
                        contentScale = ContentScale.FillBounds)
                }
                Spacer(Modifier.height(14.dp))
                // The rail: a knob that reads as draggable, moving the same piece.
                Box(
                    Modifier
                        .fillMaxWidth()
                        .height(40.dp)
                        .clip(CircleShape)
                        .background(Tone.control)
                        .border(1.dp, Tone.border, CircleShape)
                        .pointerInput(puzzle) {
                            detectDragGestures(
                                onDragStart = { xs.clear(); ys.clear() },
                                onDragEnd = { release() },
                                onDragCancel = { release() },
                            ) { change, amount ->
                                if (!sending) drag(change.position.copy(y = (captcha.top * scale)), amount.x)
                            }
                        },
                ) {
                    Box(
                        Modifier
                            .offset { IntOffset(left.roundToInt(), 0) }
                            .width(with(density) { pieceW.toDp() })
                            .height(40.dp)
                            .clip(CircleShape)
                            .background(Tone.ok.copy(alpha = 0.85f)),
                    )
                }
            }
        }
        Text("One try. If it is refused, nothing is retried - close this and sign in again. " +
            "A two-factor code that is refused is asked for again.",
            style = Type.small, modifier = Modifier.padding(top = 12.dp))
    }
}
