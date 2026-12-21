package com.omega.harness.ui

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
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
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Add
import androidx.compose.material.icons.filled.ArrowUpward
import androidx.compose.material.icons.filled.Check
import androidx.compose.material.icons.filled.Description
import androidx.compose.material.icons.filled.ExpandLess
import androidx.compose.material.icons.filled.ExpandMore
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material.icons.filled.Refresh
import androidx.compose.material.icons.filled.Shield
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.DrawerValue
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.ModalDrawerSheet
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.NavigationDrawerItem
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberDrawerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.omega.harness.ChatItem
import com.omega.harness.DiffPayload
import com.omega.harness.GitSummary
import com.omega.harness.OmegaApi
import com.omega.harness.TerminalEntry
import com.omega.harness.ThreadSummary
import kotlinx.coroutines.launch

private val MODELS = listOf(
    "gemini-helium",
    "gemini-3.5-flash-lite",
    "local_omega_llm",
    "agy",
    "agy/gemini-4-neon",
    "kilo/openrouter/free",
    "openrouter/openrouter/free",
    "nvidia/meta/llama-3.3-70b-instruct",
)

private val MODES = listOf("Normal", "Plan", "Enforced")
private val PERMS = listOf("Read", "Plan", "Full access")
private val PERM_KEYS = listOf("read", "plan", "full")

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun HarnessScreen() {
    val scope = rememberCoroutineScope()
    val drawerState = rememberDrawerState(DrawerValue.Closed)
    val listState = rememberLazyListState()

    var activeTab by remember { mutableIntStateOf(0) } // 0=Thread, 1=Diff, 2=Terminal
    var git by remember { mutableStateOf(GitSummary()) }
    var providersReady by remember { mutableStateOf<List<String>>(emptyList()) }
    var threads by remember { mutableStateOf<List<ThreadSummary>>(emptyList()) }
    var activeThreadId by remember { mutableStateOf<String?>(null) }
    var selectedModel by remember { mutableStateOf(MODELS.first()) }
    var modeIdx by remember { mutableIntStateOf(0) }
    var permIdx by remember { mutableIntStateOf(2) }
    var judgeOn by remember { mutableStateOf(true) }
    var persistentOn by remember { mutableStateOf(false) }
    var promptText by remember { mutableStateOf("") }
    var sending by remember { mutableStateOf(false) }
    var daemonOffline by remember { mutableStateOf(false) }
    var showModelSheet by remember { mutableStateOf(false) }

    var diffPayload by remember { mutableStateOf<DiffPayload?>(null) }
    var commitMsg by remember { mutableStateOf("") }
    var commitNote by remember { mutableStateOf("") }

    var termInput by remember { mutableStateOf("") }
    var termRunning by remember { mutableStateOf(false) }
    val termLogs = remember { mutableStateListOf<TerminalEntry>() }
    val messages = remember { mutableStateListOf<ChatItem>() }

    fun refreshAll() {
        scope.launch {
            runCatching {
                val st = OmegaApi.getStatus()
                git = st.git
                providersReady = st.providersReady
                persistentOn = st.persistentEnabled
                if (activeThreadId == null && st.persistentThreadId.isNotBlank()) {
                    activeThreadId = st.persistentThreadId
                }
                threads = OmegaApi.getThreads()
                daemonOffline = false
            }.onFailure {
                daemonOffline = true
            }
        }
    }

    fun loadDiff() {
        scope.launch {
            runCatching {
                diffPayload = OmegaApi.getDiff()
                diffPayload?.let { git = it.summary }
            }
        }
    }

    LaunchedEffect(Unit) { refreshAll() }
    LaunchedEffect(activeTab) { if (activeTab == 1) loadDiff() }

    ModalNavigationDrawer(
        drawerState = drawerState,
        drawerContent = {
            ModalDrawerSheet(drawerContainerColor = T3Surface) {
                Row(
                    modifier = Modifier.fillMaxWidth().padding(16.dp),
                    horizontalArrangement = Arrangement.SpaceBetween,
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Text("Threads", color = T3Text, fontWeight = FontWeight.SemiBold, fontSize = 16.sp)
                    IconButton(onClick = {
                        activeThreadId = null
                        messages.clear()
                        scope.launch { drawerState.close() }
                    }) {
                        Icon(Icons.Default.Add, contentDescription = "New thread", tint = T3Text)
                    }
                }
                HorizontalDivider(color = T3Border)
                LazyColumn(modifier = Modifier.weight(1f)) {
                    items(threads) { t ->
                        NavigationDrawerItem(
                            label = {
                                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.SpaceBetween) {
                                    Text(t.threadId, maxLines = 1, overflow = TextOverflow.Ellipsis, color = T3Text, fontSize = 13.sp)
                                    Text("${t.count}", color = T3Dim, fontSize = 12.sp)
                                }
                            },
                            selected = activeThreadId == t.threadId,
                            onClick = {
                                activeThreadId = t.threadId
                                activeTab = 0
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
            containerColor = T3Canvas,
            topBar = {
                Column(modifier = Modifier.fillMaxWidth().background(T3Canvas)) {
                    Spacer(Modifier.height(28.dp))
                    Row(
                        modifier = Modifier.fillMaxWidth().padding(horizontal = 8.dp, vertical = 6.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        IconButton(onClick = { scope.launch { drawerState.open() } }) {
                            Icon(Icons.Default.Menu, contentDescription = "Threads", tint = T3Text)
                        }
                        Text(
                            git.repo,
                            color = T3Text,
                            fontWeight = FontWeight.SemiBold,
                            fontSize = 16.sp,
                        )
                        Spacer(Modifier.width(8.dp))
                        Box(
                            modifier = Modifier
                                .border(1.dp, T3Border, RoundedCornerShape(7.dp))
                                .background(T3Surface, RoundedCornerShape(7.dp))
                                .padding(horizontal = 8.dp, vertical = 3.dp),
                        ) {
                            Text(
                                "${git.branch} · ${if (git.worktrees > 1) "${git.worktrees} wt" else "worktree"}",
                                color = T3Muted,
                                fontSize = 11.sp,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                        Spacer(Modifier.weight(1f))
                        if (persistentOn) {
                            Box(
                                modifier = Modifier
                                    .border(1.dp, T3Green.copy(alpha = 0.5f), RoundedCornerShape(6.dp))
                                    .padding(horizontal = 6.dp, vertical = 2.dp),
                            ) {
                                Text("PERSIST", color = T3Green, fontSize = 10.sp, fontWeight = FontWeight.Bold)
                            }
                            Spacer(Modifier.width(4.dp))
                        }
                        IconButton(onClick = { refreshAll(); if (activeTab == 1) loadDiff() }) {
                            Icon(Icons.Default.Refresh, contentDescription = "Refresh", tint = T3Muted, modifier = Modifier.size(19.dp))
                        }
                    }
                    HorizontalDivider(color = T3Border, thickness = 1.dp)

                    // T3 Segmented Tab Strip: Thread | Diff +X -Y | Terminal
                    Row(modifier = Modifier.fillMaxWidth()) {
                        T3TabButton(
                            label = "Thread",
                            active = activeTab == 0,
                            modifier = Modifier.weight(1f),
                            onClick = { activeTab = 0 },
                        )
                        T3DiffTabButton(
                            added = git.added,
                            deleted = git.deleted,
                            active = activeTab == 1,
                            modifier = Modifier.weight(1f),
                            onClick = { activeTab = 1 },
                        )
                        T3TabButton(
                            label = "Terminal",
                            active = activeTab == 2,
                            modifier = Modifier.weight(1f),
                            onClick = { activeTab = 2 },
                        )
                    }
                    HorizontalDivider(color = T3Border, thickness = 1.dp)
                }
            },
            bottomBar = {
                if (activeTab == 0) {
                    T3FloatingComposer(
                        promptText = promptText,
                        onPromptChange = { promptText = it },
                        selectedModel = selectedModel,
                        onModelClick = { showModelSheet = true },
                        modeLabel = MODES[modeIdx],
                        onModeClick = { modeIdx = (modeIdx + 1) % MODES.size },
                        persistentOn = persistentOn,
                        onPersistentToggle = {
                            val next = !persistentOn
                            persistentOn = next
                            scope.launch {
                                runCatching { OmegaApi.setPersistent(next, promptText.ifBlank { "active" }, activeThreadId ?: "") }
                            }
                        },
                        judgeOn = judgeOn,
                        onJudgeToggle = { judgeOn = !judgeOn },
                        sending = sending,
                        branch = git.branch,
                        providersShort = if (providersReady.isEmpty()) "offline" else providersReady.take(3).joinToString(" / "),
                        permLabel = PERMS[permIdx],
                        onPermCycle = { permIdx = (permIdx + 1) % PERMS.size },
                        onSend = {
                            val goal = promptText.trim()
                            if (goal.isEmpty() || sending) return@T3FloatingComposer
                            promptText = ""
                            messages.add(ChatItem(role = "user", model = selectedModel, answer = goal))
                            sending = true
                            scope.launch {
                                runCatching {
                                    val (tid, reply) = OmegaApi.runHarness(
                                        goal = goal,
                                        model = selectedModel,
                                        threadId = activeThreadId,
                                        permissionMode = PERM_KEYS[permIdx],
                                        interactionMode = if (modeIdx == 1) "plan" else "normal",
                                        enableDecision2Judge = judgeOn,
                                        enforcedMode = modeIdx == 2,
                                    )
                                    activeThreadId = tid
                                    if (persistentOn) {
                                        runCatching { OmegaApi.setPersistent(true, goal, tid) }
                                    }
                                    messages.add(reply)
                                    refreshAll()
                                    if (messages.isNotEmpty()) listState.animateScrollToItem(messages.lastIndex)
                                }.onFailure { err ->
                                    messages.add(ChatItem(role = "assistant", model = selectedModel, answer = "", error = err.message ?: "Request failed"))
                                }
                                sending = false
                            }
                        },
                    )
                }
            },
        ) { padding ->
            Column(modifier = Modifier.fillMaxSize().padding(padding)) {
                if (daemonOffline) {
                    Box(
                        modifier = Modifier.fillMaxWidth().background(T3Red.copy(alpha = 0.14f)).padding(horizontal = 14.dp, vertical = 8.dp),
                    ) {
                        Text("Control plane offline — run `omega ui --port 4444` in AntiGem", color = T3Red, fontSize = 12.sp)
                    }
                }

                when (activeTab) {
                    0 -> {
                        LazyColumn(
                            state = listState,
                            modifier = Modifier.weight(1f).fillMaxWidth(),
                            contentPadding = PaddingValues(horizontal = 14.dp, vertical = 14.dp),
                            verticalArrangement = Arrangement.spacedBy(16.dp),
                        ) {
                            itemsIndexed(messages) { idx, item ->
                                if (item.role == "user") {
                                    T3UserPill(item)
                                } else {
                                    T3EditorialAssistantBlock(
                                        item = item,
                                        onViewDiff = { activeTab = 1 },
                                        onApprove = {
                                            messages[idx] = item.copy(approvalPending = false, approvalDecision = "Approved")
                                        },
                                        onDecline = {
                                            messages[idx] = item.copy(approvalPending = false, approvalDecision = "Declined")
                                        },
                                    )
                                }
                            }
                        }
                    }

                    1 -> {
                        T3DiffScreen(
                            diff = diffPayload,
                            commitMsg = commitMsg,
                            onCommitMsgChange = { commitMsg = it },
                            commitNote = commitNote,
                            onCommit = {
                                val msg = commitMsg.trim()
                                if (msg.isEmpty()) return@T3DiffScreen
                                scope.launch {
                                    runCatching {
                                        val paths = diffPayload?.files?.map { it.path } ?: emptyList()
                                        val (_, out) = OmegaApi.commitAll(msg, paths)
                                        commitNote = out
                                        commitMsg = ""
                                        loadDiff()
                                    }.onFailure { commitNote = it.message ?: "Commit error" }
                                }
                            },
                        )
                    }

                    2 -> {
                        T3TerminalScreen(
                            logs = termLogs,
                            input = termInput,
                            running = termRunning,
                            onInputChange = { termInput = it },
                            onRunCmd = { cmd ->
                                val c = cmd.trim()
                                if (c.isEmpty() || termRunning) return@T3TerminalScreen
                                termInput = ""
                                termRunning = true
                                scope.launch {
                                    runCatching { termLogs.add(OmegaApi.runTerminal(c)) }
                                        .onFailure { termLogs.add(TerminalEntry(c, 1, "", it.message ?: "error", 0.0)) }
                                    termRunning = false
                                }
                            },
                        )
                    }
                }
            }
        }
    }

    if (showModelSheet) {
        ModalBottomSheet(onDismissRequest = { showModelSheet = false }, containerColor = T3Surface) {
            Column(modifier = Modifier.fillMaxWidth().padding(bottom = 24.dp)) {
                Text(
                    "Switch Model (Mid-Thread)",
                    color = T3Text,
                    fontWeight = FontWeight.SemiBold,
                    fontSize = 15.sp,
                    modifier = Modifier.padding(horizontal = 20.dp, vertical = 10.dp),
                )
                HorizontalDivider(color = T3Border)
                for (m in MODELS) {
                    val active = m == selectedModel
                    Row(
                        modifier = Modifier
                            .fillMaxWidth()
                            .clickable { selectedModel = m; showModelSheet = false }
                            .background(if (active) T3Pill else Color.Transparent)
                            .padding(horizontal = 20.dp, vertical = 14.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Text(m, color = if (active) T3Text else T3Muted, fontFamily = FontFamily.Monospace, fontSize = 13.sp)
                        if (active) Icon(Icons.Default.Check, contentDescription = null, tint = T3Text, modifier = Modifier.size(16.dp))
                    }
                }
            }
        }
    }
}

@Composable
private fun T3TabButton(label: String, active: Boolean, modifier: Modifier, onClick: () -> Unit) {
    Column(
        modifier = modifier.clickable(onClick = onClick).padding(top = 10.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Text(label, color = if (active) T3Text else T3Muted, fontSize = 13.sp, fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
        Spacer(Modifier.height(9.dp))
        Box(modifier = Modifier.fillMaxWidth().height(2.dp).background(if (active) T3Text else Color.Transparent))
    }
}

@Composable
private fun T3DiffTabButton(added: Int, deleted: Int, active: Boolean, modifier: Modifier, onClick: () -> Unit) {
    Column(
        modifier = modifier.clickable(onClick = onClick).padding(top = 10.dp),
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(4.dp)) {
            Text("Diff", color = if (active) T3Text else T3Muted, fontSize = 13.sp, fontWeight = if (active) FontWeight.SemiBold else FontWeight.Normal)
            if (added > 0 || deleted > 0) {
                Text("+$added", color = T3Green, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                Text("-$deleted", color = T3Red, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
            }
        }
        Spacer(Modifier.height(9.dp))
        Box(modifier = Modifier.fillMaxWidth().height(2.dp).background(if (active) T3Text else Color.Transparent))
    }
}

@Composable
private fun T3UserPill(item: ChatItem) {
    Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
        Column(
            modifier = Modifier
                .fillMaxWidth(0.86f)
                .border(1.dp, T3Border, RoundedCornerShape(12.dp))
                .background(T3Pill, RoundedCornerShape(12.dp))
                .padding(12.dp),
        ) {
            Text("● You · ${item.model}", color = T3Dim, fontSize = 11.sp)
            Spacer(Modifier.height(4.dp))
            Text(item.answer, color = T3Text, fontSize = 14.sp, lineHeight = 20.sp)
        }
    }
}

@Composable
private fun T3EditorialAssistantBlock(
    item: ChatItem,
    onViewDiff: () -> Unit,
    onApprove: () -> Unit,
    onDecline: () -> Unit,
) {
    var expanded by remember { mutableStateOf(false) }

    Column(modifier = Modifier.fillMaxWidth()) {
        // Collapsible T3 "Worked for X.Xs · N tools" trace
        Row(
            modifier = Modifier.clickable { expanded = !expanded }.padding(vertical = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                text = if (item.wallMs > 0) "Worked for ${"%.1f".format(item.wallMs / 1000.0)}s · ${item.toolCount} tools · ${item.model}" else item.model,
                color = T3Dim,
                fontSize = 12.sp,
                fontFamily = FontFamily.Monospace,
            )
            Icon(
                if (expanded) Icons.Default.ExpandLess else Icons.Default.ExpandMore,
                contentDescription = null,
                tint = T3Dim,
                modifier = Modifier.size(16.dp),
            )
        }

        Spacer(Modifier.height(6.dp))

        if (item.error.isNotBlank()) {
            Text("ERROR: ${item.error}", color = T3Red, fontSize = 13.sp, fontFamily = FontFamily.Monospace)
        } else {
            Text(item.answer, color = T3Text, fontSize = 14.sp, lineHeight = 21.sp)
            if (item.rationale.isNotBlank()) {
                Spacer(Modifier.height(6.dp))
                Text(item.rationale, color = T3Muted, fontSize = 13.sp, lineHeight = 19.sp)
            }
            Spacer(Modifier.height(8.dp))
            item.auditorPassed?.let { ok ->
                Text(
                    text = if (ok) "• 4-Gate Auditor: PASS" else "• 4-Gate Auditor: VETO (${item.vetoReasons.joinToString(", ")})",
                    color = if (ok) T3Green else T3Red,
                    fontSize = 12.sp,
                    fontFamily = FontFamily.Monospace,
                )
            }
            if (item.d2Summary.isNotBlank()) {
                Text("• ${item.d2Summary}", color = T3Muted, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
            }
            if (expanded && item.falsificationTest.isNotBlank()) {
                Spacer(Modifier.height(8.dp))
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .border(1.dp, T3Border, RoundedCornerShape(8.dp))
                        .background(T3Surface, RoundedCornerShape(8.dp))
                        .padding(10.dp),
                ) {
                    Text("Falsifier: ${item.falsificationTest}", color = T3Muted, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                }
            }
        }

        // Inline T3 Diff Summary Bar
        if (item.changedFiles > 0) {
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .border(1.dp, T3Border, RoundedCornerShape(10.dp))
                    .background(T3Surface, RoundedCornerShape(10.dp))
                    .padding(horizontal = 12.dp, vertical = 9.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Icon(Icons.Default.Description, contentDescription = null, tint = T3Muted, modifier = Modifier.size(15.dp))
                Spacer(Modifier.width(8.dp))
                Text("${item.changedFiles} changed files", color = T3Text, fontSize = 12.sp)
                Spacer(Modifier.width(8.dp))
                Text("+${item.added}", color = T3Green, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Spacer(Modifier.width(4.dp))
                Text("-${item.deleted}", color = T3Red, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                Spacer(Modifier.weight(1f))
                Surface(
                    color = T3Pill,
                    shape = RoundedCornerShape(7.dp),
                    border = BorderStroke(1.dp, T3Border),
                    modifier = Modifier.clickable(onClick = onViewDiff),
                ) {
                    Text("View diff", color = T3Text, fontSize = 11.sp, modifier = Modifier.padding(horizontal = 9.dp, vertical = 4.dp))
                }
            }
        }

        // Inline Approval / Sentinel Veto Card
        if (item.approvalPending || item.approvalDecision.isNotBlank()) {
            Spacer(Modifier.height(10.dp))
            Row(
                modifier = Modifier
                    .fillMaxWidth()
                    .border(1.dp, T3Border, RoundedCornerShape(10.dp))
                    .background(T3Surface, RoundedCornerShape(10.dp)),
            ) {
                Box(modifier = Modifier.width(3.dp).height(86.dp).background(T3Amber))
                Column(modifier = Modifier.padding(12.dp).fillMaxWidth()) {
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Icon(Icons.Default.Shield, contentDescription = null, tint = T3Amber, modifier = Modifier.size(15.dp))
                        Spacer(Modifier.width(6.dp))
                        Text("Minority Sentinel · ${item.model}", color = T3Text, fontSize = 12.sp, fontFamily = FontFamily.Monospace)
                    }
                    Spacer(Modifier.height(4.dp))
                    Text(
                        if (item.approvalDecision.isNotBlank()) "Decision: ${item.approvalDecision}" else "Flagged by 4-Gate Auditor — review before proceeding",
                        color = T3Muted,
                        fontSize = 12.sp,
                    )
                    if (item.approvalPending) {
                        Spacer(Modifier.height(8.dp))
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Surface(color = T3Pill, shape = RoundedCornerShape(7.dp), border = BorderStroke(1.dp, T3Border), modifier = Modifier.clickable(onClick = onApprove)) {
                                Text("Approve", color = T3Text, fontSize = 12.sp, fontWeight = FontWeight.Medium, modifier = Modifier.padding(horizontal = 12.dp, vertical = 5.dp))
                            }
                            Surface(color = Color.Transparent, shape = RoundedCornerShape(7.dp), border = BorderStroke(1.dp, T3Border), modifier = Modifier.clickable(onClick = onDecline)) {
                                Text("Decline", color = T3Muted, fontSize = 12.sp, modifier = Modifier.padding(horizontal = 12.dp, vertical = 5.dp))
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun T3FloatingComposer(
    promptText: String,
    onPromptChange: (String) -> Unit,
    selectedModel: String,
    onModelClick: () -> Unit,
    modeLabel: String,
    onModeClick: () -> Unit,
    persistentOn: Boolean,
    onPersistentToggle: () -> Unit,
    judgeOn: Boolean,
    onJudgeToggle: () -> Unit,
    sending: Boolean,
    branch: String,
    providersShort: String,
    permLabel: String,
    onPermCycle: () -> Unit,
    onSend: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxWidth()
            .background(T3Canvas)
            .imePadding()
            .navigationBarsPadding()
            .padding(horizontal = 12.dp, vertical = 8.dp),
    ) {
        Column(
            modifier = Modifier
                .fillMaxWidth()
                .border(1.dp, T3Border, RoundedCornerShape(16.dp))
                .background(T3Surface, RoundedCornerShape(16.dp))
                .padding(horizontal = 12.dp, vertical = 10.dp),
        ) {
            Box(modifier = Modifier.fillMaxWidth().padding(bottom = 10.dp)) {
                if (promptText.isEmpty()) {
                    Text("Ask for changes, follow-ups, or @file…", color = T3Dim, fontSize = 14.sp)
                }
                BasicTextField(
                    value = promptText,
                    onValueChange = onPromptChange,
                    textStyle = TextStyle(color = T3Text, fontSize = 14.sp, lineHeight = 20.sp),
                    cursorBrush = SolidColor(T3Text),
                    maxLines = 5,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Row(
                modifier = Modifier.fillMaxWidth(),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.SpaceBetween,
            ) {
                Row(
                    modifier = Modifier.weight(1f).horizontalScroll(rememberScrollState()),
                    horizontalArrangement = Arrangement.spacedBy(6.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    T3MiniPill(selectedModel.substringAfterLast('/') + " ▾", active = false, onClick = onModelClick)
                    T3MiniPill(modeLabel, active = modeLabel == "Enforced", onClick = onModeClick)
                    T3MiniPill("Persist", active = persistentOn, onClick = onPersistentToggle)
                    T3MiniPill("D2", active = judgeOn, onClick = onJudgeToggle)
                }
                Spacer(Modifier.width(8.dp))
                Box(
                    contentAlignment = Alignment.Center,
                    modifier = Modifier
                        .size(32.dp)
                        .clip(CircleShape)
                        .background(if (sending || promptText.isBlank()) T3Pill else T3Text)
                        .clickable(enabled = !sending && promptText.isNotBlank(), onClick = onSend),
                ) {
                    if (sending) {
                        CircularProgressIndicator(modifier = Modifier.size(16.dp), strokeWidth = 2.dp, color = T3Text)
                    } else {
                        Icon(
                            Icons.Default.ArrowUpward,
                            contentDescription = "Send",
                            tint = if (promptText.isBlank()) T3Dim else T3Canvas,
                            modifier = Modifier.size(18.dp),
                        )
                    }
                }
            }
        }
        Spacer(Modifier.height(6.dp))
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 4.dp),
            horizontalArrangement = Arrangement.SpaceBetween,
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(
                "⎇ $branch · ● $providersShort",
                color = T3Dim,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            Text(
                permLabel,
                color = if (permLabel == "Full access") T3Text else T3Muted,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                modifier = Modifier.clickable(onClick = onPermCycle),
            )
        }
    }
}

@Composable
private fun T3MiniPill(label: String, active: Boolean, onClick: () -> Unit) {
    Box(
        modifier = Modifier
            .border(1.dp, if (active) T3Text.copy(alpha = 0.65f) else T3Border, RoundedCornerShape(999.dp))
            .background(if (active) T3Text.copy(alpha = 0.14f) else T3Pill, RoundedCornerShape(999.dp))
            .clickable(onClick = onClick)
            .padding(horizontal = 9.dp, vertical = 4.dp),
    ) {
        Text(label, color = if (active) T3Text else T3Muted, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
    }
}

@Composable
private fun T3DiffScreen(
    diff: DiffPayload?,
    commitMsg: String,
    onCommitMsgChange: (String) -> Unit,
    commitNote: String,
    onCommit: () -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize().imePadding().navigationBarsPadding()) {
        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(4.dp),
        ) {
            if (diff == null || (diff.diffText.isBlank() && diff.statusShort.isBlank())) {
                item { Text("Working tree clean.", color = T3Dim, fontFamily = FontFamily.Monospace, fontSize = 13.sp) }
            } else {
                items(diff.files) { f ->
                    Row(
                        modifier = Modifier.fillMaxWidth().background(T3Surface, RoundedCornerShape(8.dp)).border(1.dp, T3Border, RoundedCornerShape(8.dp)).padding(horizontal = 10.dp, vertical = 7.dp),
                        horizontalArrangement = Arrangement.SpaceBetween,
                    ) {
                        Text(f.path, color = T3Text, fontSize = 12.sp, fontFamily = FontFamily.Monospace, maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.weight(1f))
                        Text("+${f.added} -${f.deleted}", color = T3Muted, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                    }
                }
                item { Spacer(Modifier.height(8.dp)) }
                val lines = diff.diffText.lines().take(400)
                items(lines) { ln ->
                    val bg = when {
                        ln.startsWith("+") && !ln.startsWith("+++") -> T3Green.copy(alpha = 0.13f)
                        ln.startsWith("-") && !ln.startsWith("---") -> T3Red.copy(alpha = 0.14f)
                        else -> Color.Transparent
                    }
                    val fg = when {
                        ln.startsWith("+") && !ln.startsWith("+++") -> T3Green
                        ln.startsWith("-") && !ln.startsWith("---") -> T3Red
                        ln.startsWith("@@") -> T3Amber
                        else -> T3Muted
                    }
                    Text(ln, color = fg, fontSize = 11.sp, fontFamily = FontFamily.Monospace, modifier = Modifier.fillMaxWidth().background(bg).padding(horizontal = 6.dp, vertical = 1.dp))
                }
            }
        }
        if (commitNote.isNotBlank()) {
            Text(commitNote, color = T3Muted, fontSize = 11.sp, fontFamily = FontFamily.Monospace, modifier = Modifier.padding(horizontal = 12.dp, vertical = 4.dp))
        }
        Row(
            modifier = Modifier.fillMaxWidth().background(T3Surface).border(1.dp, T3Border).padding(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(modifier = Modifier.weight(1f)) {
                if (commitMsg.isEmpty()) Text("Commit message…", color = T3Dim, fontSize = 13.sp)
                BasicTextField(
                    value = commitMsg,
                    onValueChange = onCommitMsgChange,
                    textStyle = TextStyle(color = T3Text, fontSize = 13.sp),
                    cursorBrush = SolidColor(T3Text),
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Spacer(Modifier.width(8.dp))
            Surface(color = T3Text, shape = RoundedCornerShape(8.dp), modifier = Modifier.clickable(onClick = onCommit)) {
                Text("Commit", color = T3Canvas, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp))
            }
        }
    }
}

@Composable
private fun T3TerminalScreen(
    logs: List<TerminalEntry>,
    input: String,
    running: Boolean,
    onInputChange: (String) -> Unit,
    onRunCmd: (String) -> Unit,
) {
    Column(modifier = Modifier.fillMaxSize().imePadding().navigationBarsPadding()) {
        Row(
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState()).padding(horizontal = 12.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            for (preset in listOf("omega-doctor", "git status --short", "omega run --providers", "python3 -m unittest tests.test_harness")) {
                T3MiniPill(preset, active = false, onClick = { onRunCmd(preset) })
            }
        }
        LazyColumn(
            modifier = Modifier.weight(1f).fillMaxWidth(),
            contentPadding = PaddingValues(12.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            items(logs) { e ->
                Column(modifier = Modifier.fillMaxWidth().border(1.dp, T3Border, RoundedCornerShape(8.dp)).background(T3Surface, RoundedCornerShape(8.dp)).padding(10.dp)) {
                    Text("$ ${e.cmd}  [rc=${e.rc} · ${e.ms.toInt()}ms]", color = if (e.rc == 0) T3Green else T3Red, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                    if (e.stdout.isNotBlank()) {
                        Spacer(Modifier.height(4.dp))
                        Text(e.stdout, color = T3Text, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                    }
                    if (e.stderr.isNotBlank()) {
                        Spacer(Modifier.height(4.dp))
                        Text(e.stderr, color = T3Red, fontSize = 11.sp, fontFamily = FontFamily.Monospace)
                    }
                }
            }
        }
        Row(
            modifier = Modifier.fillMaxWidth().background(T3Surface).border(1.dp, T3Border).padding(10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text("$ ", color = T3Dim, fontFamily = FontFamily.Monospace, fontSize = 13.sp)
            Box(modifier = Modifier.weight(1f)) {
                if (input.isEmpty()) Text("Run guarded shell command…", color = T3Dim, fontSize = 13.sp)
                BasicTextField(
                    value = input,
                    onValueChange = onInputChange,
                    textStyle = TextStyle(color = T3Text, fontSize = 13.sp, fontFamily = FontFamily.Monospace),
                    cursorBrush = SolidColor(T3Text),
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Spacer(Modifier.width(8.dp))
            Surface(color = if (running) T3Pill else T3Text, shape = RoundedCornerShape(8.dp), modifier = Modifier.clickable(enabled = !running) { onRunCmd(input) }) {
                Text(if (running) "…" else "Run", color = if (running) T3Muted else T3Canvas, fontSize = 12.sp, fontWeight = FontWeight.SemiBold, modifier = Modifier.padding(horizontal = 12.dp, vertical = 6.dp))
            }
        }
    }
}
