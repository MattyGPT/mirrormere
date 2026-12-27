package app.mirrormere.android.ui.screens

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyRow
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.AutoAwesome
import androidx.compose.material3.AssistChip
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import app.mirrormere.android.data.api.MirrormereApi
import app.mirrormere.android.data.model.AskHistoryMessage
import app.mirrormere.android.data.model.AskRequest
import app.mirrormere.android.data.model.AssetSummary
import app.mirrormere.android.ui.components.PhotoGridTile
import app.mirrormere.android.ui.theme.MirrormereColors
import kotlinx.coroutines.launch

private data class ChatBubble(
    val role: String, // "user" | "assistant"
    val text: String,
    val citedAssets: List<AssetSummary> = emptyList(),
)

@OptIn(ExperimentalLayoutApi::class)
@Composable
fun AskScreen(
    api: MirrormereApi,
    baseUrl: String,
    onClose: () -> Unit,
    onOpenLoupe: (List<AssetSummary>, Int) -> Unit,
) {
    val scope = rememberCoroutineScope()
    var messages by remember { mutableStateOf<List<ChatBubble>>(emptyList()) }
    var draft by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }

    BackHandler { onClose() }

    val starterPrompts = listOf(
        "Best family photos from this year",
        "Find sunset or beach photos",
        "Our favorite 5-star portraits",
        "Photos taken in Pittsburgh",
    )

    fun sendQuestion(question: String) {
        val clean = question.trim()
        if (clean.isBlank() || busy) return
        val history = messages.takeLast(6).map { AskHistoryMessage(it.role, it.text) }
        messages = messages + ChatBubble("user", clean)
        draft = ""
        scope.launch {
            busy = true
            try {
                val res = api.askMirrormere(
                    AskRequest(
                        question = clean,
                        history = history,
                        provider = "cloud",
                    )
                )
                messages = messages + ChatBubble(
                    role = "assistant",
                    text = res.answer.ifBlank { "Found ${res.citedAssets.size} matching photos." },
                    citedAssets = res.citedAssets,
                )
            } catch (e: Exception) {
                messages = messages + ChatBubble(
                    role = "assistant",
                    text = "Couldn't reach Ask Mirrormere: ${e.message ?: e.javaClass.simpleName}",
                )
            } finally {
                busy = false
            }
        }
    }

    Column(
        modifier = Modifier
            .fillMaxSize()
            .background(MirrormereColors.Bg)
            .imePadding(),
    ) {
        // Header
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier
                .fillMaxWidth()
                .background(MirrormereColors.BgElevated)
                .statusBarsPadding()
                .padding(horizontal = 6.dp, vertical = 8.dp),
        ) {
            IconButton(onClick = onClose) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, "Back", tint = MirrormereColors.Fg)
            }
            Icon(Icons.Filled.AutoAwesome, null, tint = MirrormereColors.Warning, modifier = Modifier.size(20.dp))
            Column {
                Text("Ask Mirrormere", fontSize = 17.sp, fontWeight = FontWeight.Bold, color = MirrormereColors.Fg)
                Text("Natural-language search & discovery", fontSize = 11.sp, color = MirrormereColors.FgMuted)
            }
        }

        // Chat Feed
        LazyColumn(
            contentPadding = PaddingValues(14.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            modifier = Modifier.weight(1f).fillMaxWidth(),
        ) {
            if (messages.isEmpty()) {
                item {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        Text(
                            text = "Ask anything about your 131k+ photo library:",
                            fontSize = 13.sp,
                            color = MirrormereColors.FgMuted,
                        )
                        FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            starterPrompts.forEach { prompt ->
                                AssistChip(
                                    onClick = { sendQuestion(prompt) },
                                    label = { Text(prompt, fontSize = 12.sp) },
                                )
                            }
                        }
                    }
                }
            }

            items(messages) { msg ->
                val isUser = msg.role == "user"
                Column(
                    horizontalAlignment = if (isUser) Alignment.End else Alignment.Start,
                    modifier = Modifier.fillMaxWidth(),
                ) {
                    Box(
                        modifier = Modifier
                            .fillMaxWidth(0.92f)
                            .clip(RoundedCornerShape(12.dp))
                            .background(if (isUser) MirrormereColors.Accent.copy(alpha = 0.2f) else MirrormereColors.BgElevated)
                            .border(
                                1.dp,
                                if (isUser) MirrormereColors.Accent.copy(alpha = 0.45f) else MirrormereColors.Border,
                                RoundedCornerShape(12.dp),
                            )
                            .padding(12.dp),
                    ) {
                        Text(text = msg.text, fontSize = 13.sp, color = MirrormereColors.Fg)
                    }

                    if (msg.citedAssets.isNotEmpty()) {
                        Spacer(Modifier.height(8.dp))
                        LazyRow(
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                            modifier = Modifier.fillMaxWidth(),
                        ) {
                            itemsIndexed(msg.citedAssets, key = { _, a -> a.id }) { idx, asset ->
                                PhotoGridTile(
                                    asset = asset,
                                    baseUrl = baseUrl,
                                    onClick = { onOpenLoupe(msg.citedAssets, idx) },
                                    modifier = Modifier.size(116.dp),
                                )
                            }
                        }
                    }
                }
            }

            if (busy) {
                item {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CircularProgressIndicator(Modifier.size(18.dp), strokeWidth = 2.dp, color = MirrormereColors.Warning)
                        Text("Searching your library…", fontSize = 12.sp, color = MirrormereColors.FgMuted)
                    }
                }
            }
        }

        // Composer
        Row(
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(8.dp),
            modifier = Modifier
                .fillMaxWidth()
                .background(MirrormereColors.BgElevated)
                .navigationBarsPadding()
                .padding(horizontal = 12.dp, vertical = 8.dp),
        ) {
            OutlinedTextField(
                value = draft,
                onValueChange = { draft = it },
                placeholder = { Text("Ask about photos, people, trips…") },
                singleLine = true,
                keyboardOptions = KeyboardOptions(imeAction = ImeAction.Send),
                keyboardActions = KeyboardActions(onSend = { sendQuestion(draft) }),
                modifier = Modifier.weight(1f),
            )
            IconButton(
                enabled = !busy && draft.isNotBlank(),
                onClick = { sendQuestion(draft) },
                modifier = Modifier
                    .size(44.dp)
                    .clip(RoundedCornerShape(10.dp))
                    .background(MirrormereColors.Accent),
            ) {
                Icon(Icons.AutoMirrored.Filled.Send, "Send", tint = Color(0xFF11121A))
            }
        }
    }
}
