package com.erelay.relay

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.ui.graphics.toArgb
import com.erelay.relay.ui.Root
import com.erelay.relay.ui.theme.RelayTheme
import com.erelay.relay.ui.theme.Palette
import com.erelay.relay.ui.theme.Tone

/**
 * The window. Everything it shows is Compose; everything it knows comes from
 * [RelayApp.core]. The tunnel is not this Activity's - closing the window is
 * not disconnecting.
 */
class MainActivity : ComponentActivity() {

    private var barsFor: Palette? = null

    /**
     * Counts "open on the home screen" requests - the notification's tap.
     * Root closes whatever sheet is open when it changes: the sheets are
     * remembered across the Activity being rebuilt, which is right for a
     * rotation and wrong for a tap on the notification, which then reopened
     * whatever was last up (the set-aside sheet, as often as not).
     */
    private val homeAsks = androidx.compose.runtime.mutableIntStateOf(0)

    private fun takeHome(intent: android.content.Intent?) {
        if (intent?.getBooleanExtra(EXTRA_HOME, false) == true) {
            homeAsks.intValue++
            intent.removeExtra(EXTRA_HOME)
        }
    }

    override fun onNewIntent(intent: android.content.Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        takeHome(intent)
    }

    private fun paintBars() {
        if (barsFor == Tone.palette) return
        barsFor = Tone.palette
        val bg = Tone.bg.toArgb()
        if (Tone.light) {
            enableEdgeToEdge(
                statusBarStyle = SystemBarStyle.light(android.graphics.Color.TRANSPARENT,
                    android.graphics.Color.TRANSPARENT),
                navigationBarStyle = SystemBarStyle.light(bg, bg),
            )
        } else {
            enableEdgeToEdge(
                statusBarStyle = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT),
                navigationBarStyle = SystemBarStyle.dark(bg),
            )
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val core = (application as RelayApp).core
        // Before the first frame, so a Black or Graphite theme does not open
        // on one frame of Midnight - and before the bars take their colour.
        Tone.palette = Palette.of(core.feel.value.theme)
        Tone.signal = core.feel.value.orbColors != "desktop"
        paintBars()
        // Only a fresh launch: a rebuild after rotation carries the old intent.
        if (savedInstanceState == null || intent?.getBooleanExtra(EXTRA_HOME, false) == true) takeHome(intent)
        setContent {
            // The bars and the window behind Compose follow the theme as it
            // changes: dark icons on a light page, and no dark flash under it.
            // Read here so a change of theme recomposes this and repaints them.
            val palette = Tone.palette
            androidx.compose.runtime.SideEffect {
                paintBars()
                window.setBackgroundDrawable(android.graphics.drawable.ColorDrawable(Tone.bg.toArgb()))
            }
            RelayTheme {
                Root(core, homeAsks.intValue)
            }
        }
    }

    companion object {
        /** On an Intent that opens this: show the home screen, nothing over it. */
        const val EXTRA_HOME = "home"
    }
}
