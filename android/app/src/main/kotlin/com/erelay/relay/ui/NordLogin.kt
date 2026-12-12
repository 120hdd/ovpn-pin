package com.erelay.relay.ui

import android.annotation.SuppressLint
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import com.erelay.relay.data.NordLogin
import com.erelay.relay.data.Said
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type
import kotlinx.coroutines.launch

/**
 * NordVPN's sign-in, in a window of our own.
 *
 * NordVPN takes an email and password only from its own pages, so the person
 * signs in on one here - a WebView over the page [begin] hands back. This app
 * watches where the window goes: NordVPN finishes the sign-in by sending it to
 * nordvpn://login?exchange_token=..., which never loads as a page, so it is
 * caught, the token is read out of it, and [finish] trades it for the service
 * credential. No password is ever read, and none passes through this app.
 *
 * The Done button is the manual half of the same thing: if the page has
 * already landed on the finishing URL but the catch above was missed, it reads
 * the window's current address and tries the token out of that.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun NordLoginWindow(
    open: Boolean,
    begin: suspend () -> Pair<Said, NordLogin?>,
    lend: suspend () -> Boolean,
    giveBack: () -> Unit,
    exchangeFrom: (String) -> String,
    finish: suspend (NordLogin, String) -> Said,
    onClose: () -> Unit,
    onDone: (String) -> Unit,
) {
    if (!open) return

    val scope = rememberCoroutineScope()
    var login by remember { mutableStateOf<NordLogin?>(null) }
    var error by remember { mutableStateOf<String?>(null) }
    // "starting" opening the sign-in, "page" the window is up, "finishing"
    // trading the token, "done" closing on success.
    var phase by remember { mutableStateOf("starting") }
    var loading by remember { mutableStateOf(true) }
    var webView by remember { mutableStateOf<WebView?>(null) }
    // Whether the page goes out through the connection that is up (see
    // PageProxy). Decides what to say when the page does not load.
    var lent by remember { mutableStateOf(false) }
    // The client below is built once; this is how it sees the current login.
    val loginNow by rememberUpdatedState(login)
    val handled = remember { booleanArrayOf(false) }

    // One place both the automatic catch and the Done button go through, so a
    // token is only ever traded once.
    fun take(url: String?): Boolean {
        val l = loginNow ?: return false
        val tok = exchangeFrom(url.orEmpty())
        if (tok.isEmpty() || handled[0]) return tok.isNotEmpty()
        handled[0] = true
        phase = "finishing"
        loading = true
        scope.launch {
            val r = finish(l, tok)
            if (r.ok) {
                phase = "done"
                onDone(r.text.ifEmpty { "Signed in to NordVPN." })
                onClose()
            } else {
                error = r.text.ifEmpty { "That sign-in did not go through. Try again." }
                handled[0] = false
                phase = "page"
                loading = false
            }
        }
        return true
    }

    // The window is the only place this app shows a web page, and while it is
    // open the page rides Relay if Relay is connected. Taken back on the way
    // out, however it closes.
    DisposableEffect(Unit) { onDispose { giveBack() } }

    LaunchedEffect(Unit) {
        phase = "starting"; loading = true; error = null; handled[0] = false
        // Before the page exists: a WebView that has started loading on the
        // bare line has already lost.
        lent = lend()
        val (said, got) = begin()
        if (!said.ok || got == null) {
            error = said.text.ifEmpty { "NordVPN did not open a sign-in. Try again." }
            loading = false
        } else {
            login = got
            phase = "page"
        }
    }

    Dialog(onDismissRequest = onClose, properties = DialogProperties(usePlatformDefaultWidth = false)) {
        Column(Modifier.fillMaxSize().background(Tone.bg)) {
            // The bar: cancel, the title, and Done.
            Row(
                Modifier.fillMaxWidth().background(Tone.card).padding(horizontal = 6.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(44.dp).clip(CircleShape).press(shape = CircleShape, sink = true) { onClose() },
                    contentAlignment = Alignment.Center,
                ) { Icon(Glyph.x, "Cancel", Modifier.size(22.dp), tint = Tone.textMuted) }
                Spacer(Modifier.width(2.dp))
                Icon(Glyph.nordvpn, null, Modifier.size(18.dp), tint = Tone.nordvpn)
                Spacer(Modifier.width(8.dp))
                Text("Sign in to NordVPN", style = Type.rowName.copy(fontSize = 16.sp),
                    modifier = Modifier.weight(1f))
                Btn("Done", { if (!take(webView?.url)) {
                    error = "Not signed in yet. Finish on the page, then tap Done."
                } }, strong = true, enabled = phase == "page")
            }

            if (loading) LinearProgressIndicator(
                Modifier.fillMaxWidth().height(2.dp), color = Tone.nordvpn, trackColor = Tone.card)

            error?.let {
                SaidLine(it, bad = true, modifier = Modifier.padding(horizontal = 14.dp, vertical = 8.dp))
            }

            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                val url = login?.url
                if (url != null) {
                    AndroidView(
                        modifier = Modifier.fillMaxSize(),
                        factory = { ctx ->
                            WebView(ctx).apply {
                                webView = this
                                settings.javaScriptEnabled = true
                                settings.domStorageEnabled = true
                                webViewClient = object : WebViewClient() {
                                    override fun shouldOverrideUrlLoading(
                                        view: WebView?, request: WebResourceRequest?,
                                    ): Boolean {
                                        val u = request?.url?.toString().orEmpty()
                                        // A nordvpn:// address never loads as a
                                        // page; the token, if any, is in it.
                                        if (take(u)) return true
                                        return u.startsWith("nordvpn:")
                                    }
                                    override fun onPageStarted(view: WebView?, u: String?, favicon: android.graphics.Bitmap?) {
                                        loading = true
                                        take(u)
                                    }
                                    override fun onReceivedError(
                                        view: WebView?, request: WebResourceRequest?,
                                        err: WebResourceError?,
                                    ) {
                                        if (request?.isForMainFrame != true) return
                                        // The page itself, not a picture on it.
                                        // A nordvpn:// address is not an error.
                                        if (request.url?.scheme == "nordvpn") return
                                        loading = false
                                        error = if (lent) {
                                            "NordVPN's page did not load through Relay. " +
                                                "Check the connection, then reopen the sign-in."
                                        } else {
                                            "NordVPN's page did not load on this line. Connect " +
                                                "Relay first (through any provider), then reopen " +
                                                "the sign-in - the page will go through it."
                                        }
                                    }
                                    override fun onPageFinished(view: WebView?, u: String?) {
                                        if (phase == "page") loading = false
                                        take(u)
                                    }
                                }
                                loadUrl(url)
                            }
                        },
                    )
                } else if (!loading) {
                    // The sign-in never opened: begin() failed, error shows above.
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("Could not open NordVPN's sign-in.", style = Type.body)
                        Spacer(Modifier.height(12.dp))
                        Btn("Close", onClose)
                    }
                }
                if (loading && login == null) CircularProgressIndicator(color = Tone.nordvpn)
            }
        }
    }
}
