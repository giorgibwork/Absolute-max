package com.omega.harness.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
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
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.Send
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Tune
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.omega.harness.ChatItem
import com.omega.harness.OmegaApi
import com.omega.harness.ProviderStatus
import com.omega.harness.PtcTool
import com.omega.harness.ThreadSummary
import kotlinx.coroutines.launch

private val AVAILABLE_MODELS = listOf(
    "gemini-3.5-flash-lite",
    "gemini-helium",
    "local_omega_llm",
    "agy",
    "agy/gemini-4-neon",
    "kilo/openrouter/free",
    "openrouter/openrouter/free",
    "nvidia/meta/llama-3.3-70b-instruct",
)

private val PERM_MODES = listOf("read", "plan", "full")

@OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)
@Composable
fun HarnessScreen() {
    val scope = rememberCoroutineScope()
    val drawerState = rememberDrawerState(DrawerValue.Closed)
    val listState = rememberLazyListState()

    var providers by remember { mutableStateOf<List<ProviderStatus>>(emptyList()) }
    var threads by remember { mutableStateOf<List<ThreadSummary>>(emptyList()) }
    var activeThreadId by remember { mutableStateOf<String?>(null) }
    var selectedModel by remember { mutableStateOf(AVAILABLE_MODELS.first()) }
    var permIndex by remember { mutableStateOf(0) }
    var judgeOn by remember { mutableStateOf(true) }
    var attachDoctor by remember { mutableStateOf(false) }
    var attachRead by remember { mutableStateOf(false) }
    var readPath by remember { mutableStateOf("omega_core/harness.py") }
    var promptText by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var daemonError by remember { mutableStateOf<String?>(null) }
    var showModelSheet by remember { mutableStateOf(false) }

    val messages = remember { mutableStateListOf<ChatItem>() }

    fun refreshMeta() {
        scope.launch {
            runCatching {
                providers = OmegaApi.getProviders()
                threads = OmegaApi.getThreads()
                daemonError = null
            }.onFailure {
                daemonError = "Daemon offline — run `omega ui --port 4444` in AntiGem"
            }
        }
    }

    LaunchedEffect(Unit) { refreshMeta() }

    ModalNavigationDrawer(
        drawerState = drawerState,
        drawerContent = {
            ModalDrawerSheet(drawerContainerColor = OmegaSurface) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("SQLite Threads", fontWeight = FontWeight.Bold, fontSize = 18.sp)
                    IconButton(onClick = {
                        activeThreadId = null
                        messages.clear()
                        scope.launch { drawerState.close() }
                    }) {
                        Icon(Icons.Default.Add, contentDescription = "New thread")
                    }
                }
                HorizontalDivider(color = OmegaSurfaceAlt)
                LazyColumn(modifier = Modifier.weight(1f)) {
                    items(threads) { t ->
                        NavigationDrawerItem(
                            label = {
                                Text(
                                    "${t.threadId} (${t.count})",
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            },
                            selected = activeThreadId == t.threadId,
                            onClick = {
                                activeThreadId = t.threadId
                                scope.launch {
                                    drawerState.close()
                                    runCatching {
                                        val evs = OmegaApi.getThreadEvents(t.threadId)
                                        messages.clear()
                                        messages.addAll(evs)
                                    }
                                }
                            },
                            modifier = Modifier.padding(horizontal = 8.dp, vertical = 2.dp),
                        )
                    }
                }
            }
        },
    ) {
        Scaffold(
            containerColor = OmegaBg,
            topBar = {
                TopAppBar(
                    colors = TopAppBarDefaults.topAppBarColors(containerColor = OmegaSurface),
                    navigationIcon = {
                        IconButton(onClick = { scope.launch { drawerState.open() } }) {
                            Icon(Icons.Default.Menu, contentDescription = "Threads")
                        }
                    },
                    title = {
                        Column {
                            Text("OMEGA Harness", fontWeight = FontWeight.Bold, fontSize = 16.sp)
                            Text(
                                text = activeThreadId ?: "New thread · switch models anytime",
                                fontSize = 11.sp,
                                color = OmegaMuted,
                                maxLines = 1,
                                overflow = TextOverflow.Ellipsis,
                            )
                        }
                    },
                    actions = {
                        Surface(
                            color = OmegaSurfaceAlt,
                            shape = RoundedCornerShape(10.dp),
                            modifier = Modifier
                                .clip(RoundedCornerShape(10.dp))
                                .clickable { showModelSheet = true }
                                .padding(horizontal = 4.dp),
                        ) {
                            Row(
                                modifier = Modifier.padding(horizontal = 10.dp, vertical = 6.dp),
                                verticalAlignment = Alignment.CenterVertically,
                            ) {
                                Icon(Icons.Default.Tune, contentDescription = null, modifier = Modifier.size(14.dp), tint = OmegaAccent)
                                Spacer(Modifier.width(6.dp))
                                Text(
                                    selectedModel.substringAfterLast('/'),
                                    fontSize = 12.sp,
                                    fontWeight = FontWeight.SemiBold,
                                    maxLines = 1,
                                )
                            }
                        }
                        IconButton(onClick = { refreshMeta() }) {
                            Icon(Icons.Default.Refresh, contentDescription = "Refresh")
                        }
                    },
                )
            },
            bottomBar = {
                Surface(
                    color = OmegaSurface,
                    tonalElevation = 4.dp,
                    modifier = Modifier.fillMaxWidth().imePadding().navigationBarsPadding(),
                ) {
                    Column(modifier = Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) {
                        Row(
                            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()),
                            horizontalArrangement = Arrangement.spacedBy(6.dp),
                        ) {
                            FilterChip(
                                selected = permIndex == 2,
                                onClick = { permIndex = (permIndex + 1) % PERM_MODES.size },
                                label = { Text("perm: ${PERM_MODES[permIndex]}", fontSize = 12.sp) },
                            )
                            FilterChip(
                                selected = judgeOn,
                                onClick = { judgeOn = !judgeOn },
                                label = { Text("D2 Judge", fontSize = 12.sp) },
                            )
                            FilterChip(
                                selected = attachDoctor,
                                onClick = { attachDoctor = !attachDoctor },
                                label = { Text("+ doctor", fontSize = 12.sp) },
                            )
                            FilterChip(
                                selected = attachRead,
                                onClick = { attachRead = !attachRead },
                                label = { Text("+ read", fontSize = 12.sp) },
                            )
                        }
                        if (attachRead) {
                            Spacer(Modifier.height(6.dp))
                            OutlinedTextField(
                                value = readPath,
                                onValueChange = { readPath = it },
                                singleLine = true,
                                label = { Text("Relative file path") },
                                modifier = Modifier.fillMaxWidth(),
                            )
                        }
                        Spacer(Modifier.height(6.dp))
                        Row(verticalAlignment = Alignment.CenterVertically) {
                            OutlinedTextField(
                                value = promptText,
                                onValueChange = { promptText = it },
                                placeholder = { Text("Goal or task…") },
                                maxLines = 4,
                                modifier = Modifier.weight(1f),
                                shape = RoundedCornerShape(14.dp),
                            )
                            Spacer(Modifier.width(8.dp))
                            Surface(
                                color = if (sending || promptText.isBlank()) OmegaSurfaceAlt else OmegaAccent,
                                shape = CircleShape,
                                modifier = Modifier
                                    .size(48.dp)
                                    .clip(CircleShape)
                                    .clickable(enabled = !sending && promptText.isNotBlank()) {
                                        val goal = promptText.trim()
                                        promptText = ""
                                        val tools = buildList {
                                            if (attachDoctor) add(PtcTool("bash", mapOf("cmd" to "omega-doctor")))
                                            if (attachRead && readPath.isNotBlank()) {
                                                add(PtcTool("read", mapOf("path" to readPath.trim(), "max_bytes" to 8000)))
                                            }
                                        }
                                        messages.add(ChatItem(role = "user", model = selectedModel, answer = goal))
                                        sending = true
                                        scope.launch {
                                            runCatching {
                                                val (tid, reply) = OmegaApi.runHarness(
                                                    goal = goal,
                                                    model = selectedModel,
                                                    threadId = activeThreadId,
                                                    permissionMode = PERM_MODES[permIndex],
                                                    enableDecision2Judge = judgeOn,
                                                    tools = tools,
                                                )
                                                activeThreadId = tid
                                                messages.add(reply)
                                                threads = OmegaApi.getThreads()
                                                if (messages.isNotEmpty()) listState.animateScrollToItem(messages.lastIndex)
                                            }.onFailure { err ->
                                                messages.add(
                                                    ChatItem(
                                                        role = "assistant",
                                                        model = selectedModel,
                                                        answer = "",
                                                        error = err.message ?: "Request failed",
                                                    )
                                                )
                                            }
                                            sending = false
                                        }
                                    },
                            ) {
                                Box(contentAlignment = Alignment.Center) {
                                    if (sending) {
                                        CircularProgressIndicator(modifier = Modifier.size(20.dp), strokeWidth = 2.dp, color = Color.White)
                                    } else {
                                        Icon(Icons.AutoMirrored.Filled.Send, contentDescription = "Send", tint = Color.White)
                                    }
                                }
                            }
                        }
                    }
                }
            },
        ) { padding ->
            Column(modifier = Modifier.fillMaxSize().padding(padding)) {
                // Live Provider Strip
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(OmegaSurface)
                        .horizontalScroll(rememberScrollState())
                        .padding(horizontal = 12.dp, vertical = 6.dp),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                ) {
                    for (p in providers) {
                        val color = if (p.ready) OmegaPass else OmegaVeto
                        Box(
                            modifier = Modifier
                                .border(1.dp, color.copy(alpha = 0.45f), RoundedCornerShape(999.dp))
                                .background(color.copy(alpha = 0.12f), RoundedCornerShape(999.dp))
                                .padding(horizontal = 9.dp, vertical = 3.dp),
                        ) {
                            Text("${if (p.ready) "●" else "○"} ${p.name}", fontSize = 11.sp, color = color)
                        }
                    }
                }

                daemonError?.let { msg ->
                    Box(
                        modifier = Modifier
                            .fillMaxWidth()
                            .background(OmegaVeto.copy(alpha = 0.18f))
                            .padding(horizontal = 12.dp, vertical = 8.dp),
                    ) {
                        Text(msg, color = OmegaVeto, fontSize = 12.sp, fontWeight = FontWeight.Medium)
                    }
                }

                LazyColumn(
                    state = listState,
                    modifier = Modifier.weight(1f).fillMaxWidth(),
                    contentPadding = PaddingValues(12.dp),
                    verticalArrangement = Arrangement.spacedBy(10.dp),
                ) {
                    items(messages) { item ->
                        MessageCard(item)
                    }
                }
            }
        }
    }

    if (showModelSheet) {
        ModalBottomSheet(
            onDismissRequest = { showModelSheet = false },
            containerColor = OmegaSurface,
        ) {
            Column(modifier = Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
                Text(
                    "Switch Model (Mid-Thread)",
                    fontWeight = FontWeight.Bold,
                    fontSize = 16.sp,
                    modifier = Modifier.padding(horizontal = 20.dp, vertical = 10.dp),
                )
                for (m in AVAILABLE_MODELS) {
                    val active = m == selectedModel
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable {
                                selectedModel = m
                                showModelSheet = false
                            }
                            .background(if (active) OmegaAccent.copy(alpha = 0.16f) else Color.Transparent)
                            .padding(horizontal = 20.dp, vertical = 14.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(m, fontWeight = if (active) FontWeight.Bold else FontWeight.Normal)
                        if (active) Text("ACTIVE", color = OmegaAccent, fontSize = 12.sp, fontWeight = FontWeight.Bold)
                    }
                }
            }
        }
    }
}

@OptIn(ExperimentalLayoutApi::class)
@Composable
private fun MessageCard(item: ChatItem) {
    val isUser = item.role == "user"
    val bg = if (isUser) Color(0xFF101C33) else OmegaSurface
    val border = if (isUser) OmegaAccent.copy(alpha = 0.45f) else OmegaSurfaceAlt

    Column(
        modifier = Modifier
            .fillMaxWidth()
            .border(1.dp, border, RoundedCornerShape(14.dp))
            .background(bg, RoundedCornerShape(14.dp))
            .padding(12.dp),
    ) {
        FlowRow(
            horizontalArrangement = Arrangement.spacedBy(6.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            BadgeChip(
                text = if (item.wallMs > 0) "${item.model} · ${item.wallMs.toInt()}ms" else item.model,
                color = OmegaAccent,
            )
            item.auditorPassed?.let { passed ->
                BadgeChip(
                    text = if (passed) "4-Gate PASS" else "VETO: ${item.vetoReasons.joinToString(",")}",
                    color = if (passed) OmegaPass else OmegaVeto,
                )
            }
            if (item.d2Summary.isNotBlank()) {
                BadgeChip(text = item.d2Summary, color = OmegaMuted)
            }
        }
        Spacer(Modifier.height(8.dp))
        if (item.error.isNotBlank()) {
            Text("ERROR: ${item.error}", color = OmegaVeto, fontSize = 14.sp)
        } else {
            Text(item.answer, fontSize = 14.sp, lineHeight = 20.sp)
            if (item.rationale.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(item.rationale, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.84f), lineHeight = 19.sp)
            }
            if (item.falsificationTest.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .background(OmegaBg, RoundedCornerShape(8.dp))
                        .padding(8.dp),
                ) {
                    Text(
                        "Falsifier: ${item.falsificationTest}",
                        fontSize = 11.sp,
                        fontFamily = FontFamily.Monospace,
                        color = OmegaMuted,
                    )
                }
            }
        }
    }
}

@Composable
private fun BadgeChip(text: String, color: Color) {
    Box(
        modifier = Modifier
            .background(color.copy(alpha = 0.16f), RoundedCornerShape(6.dp))
            .padding(horizontal = 7.dp, vertical = 2.dp),
    ) {
        Text(text, color = color, fontSize = 11.sp, fontWeight = FontWeight.SemiBold)
    }
}
