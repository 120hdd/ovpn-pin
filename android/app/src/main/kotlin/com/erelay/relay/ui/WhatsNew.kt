package com.erelay.relay.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Dialog
import com.erelay.relay.data.WhatsNew
import com.erelay.relay.ui.theme.Tone
import com.erelay.relay.ui.theme.Type

/**
 * What changed, once, in the middle of the screen after an update. Several
 * releases (a copy that skipped one) get a heading each; one does not need it.
 */
@Composable
fun WhatsNewDialog(entries: List<WhatsNew.Entry>, onClose: () -> Unit) {
    if (entries.isEmpty()) return
    val shape = RoundedCornerShape(18.dp)
    Dialog(onDismissRequest = onClose) {
        Column(
            Modifier.fillMaxWidth().heightIn(max = 560.dp)
                .clip(shape).background(Tone.bg).border(BorderStroke(1.dp, Tone.border), shape)
                .padding(horizontal = 20.dp, vertical = 18.dp),
        ) {
            Text("WHAT'S NEW", style = Type.kicker.copy(color = Tone.ok))
            Spacer(Modifier.height(2.dp))
            Text("Relay ${entries.first().version}", style = Type.rowName.copy(fontSize = 20.sp, color = Tone.text))
            Spacer(Modifier.height(8.dp))
            Column(Modifier.weight(1f, fill = false).verticalScroll(rememberScrollState())) {
                entries.forEachIndexed { index, e ->
                    if (index > 0) {
                        Spacer(Modifier.height(14.dp))
                        Box(Modifier.fillMaxWidth().height(1.dp).background(Tone.divider))
                        Spacer(Modifier.height(12.dp))
                    }
                    if (entries.size > 1) {
                        Text(
                            if (e.date.isEmpty()) e.version else "${e.version}   ${e.date}",
                            style = Type.small.copy(color = Tone.textMuted),
                        )
                        Spacer(Modifier.height(4.dp))
                    }
                    for (item in e.items) {
                        Row(Modifier.padding(vertical = 5.dp), verticalAlignment = Alignment.Top) {
                            // A short rule, not a bullet: a few plain sentences.
                            Box(Modifier.padding(top = 10.dp).width(7.dp).height(1.dp).background(Tone.ok))
                            Spacer(Modifier.width(9.dp))
                            Text(item, style = Type.body.copy(color = Tone.text))
                        }
                    }
                }
            }
            Spacer(Modifier.height(12.dp))
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
                Btn("Got it", onClose, strong = true)
            }
        }
    }
}
