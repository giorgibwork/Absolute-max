// Staged for debug/CI build in giorgibwork/antigem (never installed to physical phone without owner authorization).
package ai.antigem.ui.missions

import ai.antigem.data.intake.CommandCenterSnapshot
import ai.antigem.data.intake.ConnectionHealth
import ai.antigem.data.intake.OmegaCommandCenterContract
import ai.antigem.data.intake.PendingApprovalItem
import ai.antigem.data.intake.SurfaceTab
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.outlined.ArrowBack
import androidx.compose.material.icons.outlined.Lock
import androidx.compose.material.icons.outlined.Refresh
import androidx.compose.material.icons.outlined.WarningAmber
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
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

// OLED tokens matching MissionQueueScreen.kt / OmegaLiveActivityBox.kt
private val CcBgCanvas = Color(0xFF000000)
private val CcSurface1 = Color(0xFF0D1014)
private val CcSurface2 = Color(0xFF141920)
private val CcBorder = Color(0xFF1F2630)
private val CcTextPrimary = Color(0xFFF4F7FA)
private val CcTextSecondary = Color(0xFF9AA7B8)
private val CcTextTertiary = Color(0xFF6E7B8C)
private val CcCyan = Color(0xFF22D3EE)
private val CcEmerald = Color(0xFF10B981)
private val CcAmber = Color(0xFFF59E0B)
private val CcCrimson = Color(0xFFF43F5E)

private fun healthAccent(health: ConnectionHealth): Color = when (health) {
    ConnectionHealth.HEALTHY_ACTIVE -> CcCyan
    ConnectionHealth.HEALTHY_IDLE -> CcEmerald
    ConnectionHealth.STALE_STATE -> CcAmber
    ConnectionHealth.DISCONNECTED_OR_MISSING -> CcCrimson
}

private fun healthLabel(health: ConnectionHealth): String = when (health) {
    ConnectionHealth.HEALTHY_ACTIVE -> "ACTIVE"
    ConnectionHealth.HEALTHY_IDLE -> "IDLE"
    ConnectionHealth.STALE_STATE -> "STALE"
    ConnectionHealth.DISCONNECTED_OR_MISSING -> "OFFLINE"
}

@Composable
fun OmegaCommandCenterScreen(
    snapshot: CommandCenterSnapshot,
    onClose: () -> Unit,
    onRefresh: () -> Unit,
    onOpenInChat: (String) -> Unit,
    onSubmitApproval: (missionId: String, approvedHash: String, currentHash: String, decision: String) -> Unit,
    initialTab: SurfaceTab = SurfaceTab.ACTIVE_MISSION,
    modifier: Modifier = Modifier
) {
    var selectedTab by remember { mutableStateOf(initialTab) }

    Column(
        modifier = modifier
            .fillMaxSize()
            .background(CcBgCanvas)
            .statusBarsPadding()
            .navigationBarsPadding()
    ) {
        CommandCenterHeader(
            snapshot = snapshot,
            onClose = onClose,
            onRefresh = onRefresh
        )

        if (!snapshot.isHealthy) {
            StaleOrDisconnectedBanner(snapshot = snapshot)
        }

        SurfaceTabBar(
            selectedTab = selectedTab,
            onSelect = { selectedTab = it }
        )

        LazyColumn(
            modifier = Modifier
                .fillMaxSize()
                .padding(horizontal = 14.dp, vertical = 10.dp),
            verticalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            item {
                when (selectedTab) {
                    SurfaceTab.CONVERSATION -> ConversationSurfacePanel(
                        snapshot = snapshot,
                        onOpenInChat = onOpenInChat
                    )
                    SurfaceTab.ACTIVE_MISSION -> ActiveMissionSurfacePanel(
                        snapshot = snapshot,
                        onSubmitApproval = onSubmitApproval
                    )
                    SurfaceTab.EVIDENCE_INSPECTOR -> EvidenceInspectorSurfacePanel(snapshot = snapshot)
                    SurfaceTab.EXPERIMENT_COMPARISON -> ExperimentComparisonSurfacePanel(snapshot = snapshot)
                    SurfaceTab.WORKFORCE -> WorkforceSurfacePanel(snapshot = snapshot)
                    SurfaceTab.EVOLUTION_LAB -> EvolutionLabSurfacePanel(snapshot = snapshot)
                    SurfaceTab.PERSONAL_MEMORY -> PersonalMemorySurfacePanel(snapshot = snapshot)
                }
            }
        }
    }
}

@Composable
private fun CommandCenterHeader(
    snapshot: CommandCenterSnapshot,
    onClose: () -> Unit,
    onRefresh: () -> Unit
) {
    val accent = healthAccent(snapshot.connectionHealth)
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 10.dp, vertical = 8.dp),
        verticalAlignment = Alignment.CenterVertically
    ) {
        IconButton(onClick = onClose) {
            Icon(
                imageVector = Icons.AutoMirrored.Outlined.ArrowBack,
                contentDescription = "Back",
                tint = CcTextPrimary
            )
        }
        Column(modifier = Modifier.weight(1f)) {
            Text(
                text = "OMEGA Command Center",
                color = CcTextPrimary,
                fontSize = 16.sp,
                fontWeight = FontWeight.Bold
            )
            Text(
                text = "v${snapshot.schemaVersion} · seq #${snapshot.seq} · snap #${snapshot.snapshotSeq} · ${snapshot.stateHash.take(10).ifBlank { "no-hash" }}",
                color = CcTextTertiary,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis
            )
        }
        Row(
            modifier = Modifier
                .clip(RoundedCornerShape(50.dp))
                .background(accent.copy(alpha = 0.14f))
                .border(1.dp, accent, RoundedCornerShape(50.dp))
                .padding(horizontal = 10.dp, vertical = 4.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            Box(
                modifier = Modifier
                    .size(7.dp)
                    .clip(CircleShape)
                    .background(accent)
            )
            Text(
                text = healthLabel(snapshot.connectionHealth),
                color = accent,
                fontSize = 11.sp,
                fontWeight = FontWeight.Bold,
                fontFamily = FontFamily.Monospace
            )
        }
        IconButton(onClick = onRefresh) {
            Icon(
                imageVector = Icons.Outlined.Refresh,
                contentDescription = "Refresh",
                tint = CcCyan
            )
        }
    }
}

@Composable
private fun StaleOrDisconnectedBanner(snapshot: CommandCenterSnapshot) {
    val isMissing = snapshot.connectionHealth == ConnectionHealth.DISCONNECTED_OR_MISSING
    val accent = if (isMissing) CcCrimson else CcAmber
    val headline = if (isMissing) {
        "DISCONNECTED / MISSING STATE — NOT HEALTHY IDLE"
    } else {
        val age = snapshot.ageSeconds?.toLong()?.toString() ?: "?"
        "STALE STATE (${age}s > ${snapshot.staleAfterSec.toLong()}s) — NOT HEALTHY IDLE"
    }
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = accent.copy(alpha = 0.12f),
        border = BorderStroke(1.dp, accent),
        modifier = Modifier
            .fillMaxWidth()
            .padding(horizontal = 14.dp, vertical = 4.dp)
    ) {
        Row(
            modifier = Modifier.padding(12.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp)
        ) {
            Icon(
                imageVector = Icons.Outlined.WarningAmber,
                contentDescription = null,
                tint = accent,
                modifier = Modifier.size(20.dp)
            )
            Column(modifier = Modifier.weight(1f)) {
                Text(
                    text = headline,
                    color = accent,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    fontFamily = FontFamily.Monospace
                )
                Text(
                    text = snapshot.healthReason,
                    color = CcTextSecondary,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace
                )
            }
        }
    }
}

@Composable
private fun SurfaceTabBar(
    selectedTab: SurfaceTab,
    onSelect: (SurfaceTab) -> Unit
) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .horizontalScroll(rememberScrollState())
            .padding(horizontal = 14.dp, vertical = 6.dp),
        horizontalArrangement = Arrangement.spacedBy(8.dp)
    ) {
        SurfaceTab.entries.forEach { tab ->
            val selected = tab == selectedTab
            Box(
                modifier = Modifier
                    .clip(RoundedCornerShape(50.dp))
                    .background(if (selected) CcCyan.copy(alpha = 0.18f) else CcSurface1)
                    .border(1.dp, if (selected) CcCyan else CcBorder, RoundedCornerShape(50.dp))
                    .clickable { onSelect(tab) }
                    .padding(horizontal = 12.dp, vertical = 7.dp)
            ) {
                Text(
                    text = tab.label,
                    color = if (selected) CcCyan else CcTextSecondary,
                    fontSize = 12.sp,
                    fontWeight = if (selected) FontWeight.Bold else FontWeight.Medium
                )
            }
        }
    }
}

@Composable
private fun SectionCard(
    title: String,
    subtitle: String = "",
    content: @Composable () -> Unit
) {
    Surface(
        shape = RoundedCornerShape(14.dp),
        color = CcSurface1,
        border = BorderStroke(1.dp, CcBorder),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(8.dp)
        ) {
            Text(
                text = title,
                color = CcTextPrimary,
                fontSize = 14.sp,
                fontWeight = FontWeight.Bold
            )
            if (subtitle.isNotBlank()) {
                Text(
                    text = subtitle,
                    color = CcTextTertiary,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace
                )
            }
            content()
        }
    }
}

@Composable
private fun ConversationSurfacePanel(
    snapshot: CommandCenterSnapshot,
    onOpenInChat: (String) -> Unit
) {
    val c = snapshot.conversation
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        SectionCard(
            title = "1 · Conversation & Maximizer Intent",
            subtitle = "domain=${c.domain} · mode=${c.requestedMode} · auth=${c.authorizationStatus}"
        ) {
            Text(
                text = c.originalRequest.ifBlank { "No active operator goal" },
                color = CcTextPrimary,
                fontSize = 13.sp
            )
            if (c.upgradedObjective.isNotBlank()) {
                Text(
                    text = "Upgraded: ${c.upgradedObjective}",
                    color = CcCyan,
                    fontSize = 12.sp
                )
            }
            Text(
                text = "Mechanisms=${c.candidateMechanismsCount} · Steers=${c.pendingSteers} · Follow-ups=${c.pendingFollowups}",
                color = CcTextSecondary,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace
            )
            if (c.lastDiagnosis.isNotBlank()) {
                Text(
                    text = "Diagnosis: ${c.lastDiagnosis}",
                    color = CcAmber,
                    fontSize = 11.sp
                )
            }
            if (c.goal.isNotBlank()) {
                OutlinedButton(
                    onClick = { onOpenInChat(c.goal) },
                    border = BorderStroke(1.dp, CcCyan),
                    colors = ButtonDefaults.outlinedButtonColors(
                        containerColor = CcSurface2,
                        contentColor = CcCyan
                    ),
                    modifier = Modifier.fillMaxWidth()
                ) {
                    Text("Open Mission in Chat", fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }
}

@Composable
private fun ActiveMissionSurfacePanel(
    snapshot: CommandCenterSnapshot,
    onSubmitApproval: (String, String, String, String) -> Unit
) {
    val m = snapshot.activeMission
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        SectionCard(
            title = "2 · Active Mission (${m.missionId.ifBlank { "NONE" }})",
            subtitle = "kernel=${m.kernelState} · mode=${m.mode} · pass ${m.passNum}/${m.maxPasses} · rev ${m.contractRev}"
        ) {
            Text(
                text = m.goal.ifBlank { "No active mission loaded" },
                color = CcTextPrimary,
                fontSize = 13.sp
            )
            Text(
                text = "contract=${m.contractHash.take(12).ifBlank { "none" }} · tasks ${m.tasksCompleted}/${m.tasksTotal} · chain=${if (m.eventChainValid) "VALID" else "UNVERIFIED"}",
                color = CcTextSecondary,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace
            )
            if (m.lastError.isNotBlank()) {
                Text(
                    text = "Last error: ${m.lastError}",
                    color = CcCrimson,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace
                )
            }
        }

        OmegaLiveActivityBox()

        SectionCard(
            title = "Contract-Locked Approvals (${m.pendingApprovals.size})",
            subtitle = "current_contract_hash=${snapshot.contractHash.take(12).ifBlank { "none" }}"
        ) {
            if (m.pendingApprovals.isEmpty()) {
                Text("No pending approvals.", color = CcTextTertiary, fontSize = 12.sp)
            } else {
                m.pendingApprovals.forEach { apr ->
                    ApprovalGateCard(
                        approval = apr,
                        currentContractHash = snapshot.contractHash,
                        isHealthy = snapshot.isHealthy,
                        onSubmitApproval = onSubmitApproval
                    )
                }
            }
        }
    }
}

@Composable
private fun ApprovalGateCard(
    approval: PendingApprovalItem,
    currentContractHash: String,
    isHealthy: Boolean,
    onSubmitApproval: (String, String, String, String) -> Unit
) {
    val hashMatches = OmegaCommandCenterContract.canExecuteApproval(
        approvedHash = approval.contractHash,
        currentHash = currentContractHash
    )
    val canApprove = hashMatches && isHealthy
    Surface(
        shape = RoundedCornerShape(10.dp),
        color = CcSurface2,
        border = BorderStroke(1.dp, if (hashMatches) CcBorder else CcCrimson),
        modifier = Modifier.fillMaxWidth()
    ) {
        Column(
            modifier = Modifier.padding(10.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp)
        ) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp)
            ) {
                Icon(
                    imageVector = Icons.Outlined.Lock,
                    contentDescription = null,
                    tint = if (hashMatches) CcCyan else CcCrimson,
                    modifier = Modifier.size(15.dp)
                )
                Text(
                    text = "${approval.actionClass} · ${approval.approvalId}",
                    color = CcTextPrimary,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Bold,
                    fontFamily = FontFamily.Monospace
                )
            }
            if (approval.summary.isNotBlank()) {
                Text(approval.summary, color = CcTextSecondary, fontSize = 12.sp)
            }
            Text(
                text = if (hashMatches) {
                    "hash=${approval.contractHash.take(12)} (MATCHED)"
                } else {
                    "STALE APPROVAL LOCKED (${approval.contractHash.take(8)} != ${currentContractHash.take(8)})"
                },
                color = if (hashMatches) CcEmerald else CcCrimson,
                fontSize = 11.sp,
                fontFamily = FontFamily.Monospace
            )
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(8.dp)
            ) {
                Button(
                    onClick = {
                        onSubmitApproval(
                            approval.missionId,
                            approval.contractHash,
                            currentContractHash,
                            "APPROVED"
                        )
                    },
                    enabled = canApprove,
                    colors = ButtonDefaults.buttonColors(
                        containerColor = CcCyan,
                        contentColor = Color.Black,
                        disabledContainerColor = CcBorder,
                        disabledContentColor = CcTextTertiary
                    ),
                    modifier = Modifier
                        .weight(1f)
                        .height(40.dp)
                ) {
                    Text(
                        text = if (canApprove) "Approve" else "Locked",
                        fontSize = 12.sp,
                        fontWeight = FontWeight.Bold
                    )
                }
                OutlinedButton(
                    onClick = {
                        onSubmitApproval(
                            approval.missionId,
                            approval.contractHash,
                            currentContractHash,
                            "REJECTED"
                        )
                    },
                    border = BorderStroke(1.dp, CcCrimson),
                    colors = ButtonDefaults.outlinedButtonColors(
                        containerColor = CcBgCanvas,
                        contentColor = CcCrimson
                    ),
                    modifier = Modifier
                        .weight(1f)
                        .height(40.dp)
                ) {
                    Text("Reject", fontSize = 12.sp, fontWeight = FontWeight.SemiBold)
                }
            }
        }
    }
}

@Composable
private fun EvidenceInspectorSurfacePanel(snapshot: CommandCenterSnapshot) {
    val ev = snapshot.evidenceInspector
    SectionCard(
        title = "3 · Evidence Inspector",
        subtitle = "claims=${ev.claimsCount} · receipts=${ev.sourceReceiptsCount} · families=${ev.independentFamilies} · collapsed=${ev.collapsedSyndicates}"
    ) {
        Text(
            text = "Vault indexed docs: ${ev.vaultDocsCount} · Independent clusters: ${ev.independentClusters}",
            color = CcTextSecondary,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace
        )
        if (ev.recentClaims.isEmpty()) {
            Text("No verified claim receipts recorded yet.", color = CcTextTertiary, fontSize = 12.sp)
        } else {
            ev.recentClaims.forEach { cl ->
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(CcSurface2)
                        .padding(10.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(
                            text = "${cl.id} · exit=${cl.exitCode ?: "?"} · ${cl.outputHash.take(10)}",
                            color = CcCyan,
                            fontSize = 11.sp,
                            fontFamily = FontFamily.Monospace
                        )
                        Text(cl.claim.ifBlank { cl.command }, color = CcTextPrimary, fontSize = 12.sp)
                    }
                }
            }
        }
    }
}

@Composable
private fun ExperimentComparisonSurfacePanel(snapshot: CommandCenterSnapshot) {
    val lab = snapshot.experimentComparison
    SectionCard(
        title = "4 · Experiment Comparison",
        subtitle = "experiments=${lab.experimentsCount} · beliefs=${lab.beliefsCount}"
    ) {
        if (lab.experiments.isEmpty()) {
            Text("No discriminating experiments recorded yet.", color = CcTextTertiary, fontSize = 12.sp)
        } else {
            lab.experiments.forEach { exp ->
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(CcSurface2)
                        .padding(10.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(3.dp)) {
                        Text(
                            text = "${exp.experimentId} · ${exp.state} · verdict=${exp.verdict.ifBlank { "PENDING" }}",
                            color = if (exp.verdict == "RETAIN") CcEmerald else CcCyan,
                            fontSize = 11.sp,
                            fontWeight = FontWeight.Bold,
                            fontFamily = FontFamily.Monospace
                        )
                        Text(exp.hypothesis, color = CcTextPrimary, fontSize = 12.sp)
                        Text(
                            text = "trials ${exp.completedTrials}/${exp.totalTrials} · interrupted=${exp.interruptedDetected}",
                            color = CcTextSecondary,
                            fontSize = 11.sp,
                            fontFamily = FontFamily.Monospace
                        )
                    }
                }
            }
        }
    }
}

@Composable
private fun WorkforceSurfacePanel(snapshot: CommandCenterSnapshot) {
    val wf = snapshot.workforce
    SectionCard(
        title = "5 · Unified Workforce (\$0 Free-First)",
        subtitle = "qualified=${wf.qualifiedCount}/${wf.routesCount} · degraded=${wf.degradedCount} · max_spend=\$${wf.maxSpendUsd}"
    ) {
        if (wf.routes.isEmpty()) {
            Text("No qualified provider routes yet.", color = CcTextTertiary, fontSize = 12.sp)
        } else {
            wf.routes.forEach { r ->
                val accent = when {
                    r.qualified -> CcEmerald
                    r.available -> CcAmber
                    else -> CcCrimson
                }
                Row(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(CcSurface2)
                        .padding(10.dp),
                    verticalAlignment = Alignment.CenterVertically
                ) {
                    Column(modifier = Modifier.weight(1f)) {
                        Text(
                            text = "${r.providerId} (${r.capabilityTier})",
                            color = CcTextPrimary,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold,
                            fontFamily = FontFamily.Monospace
                        )
                        Text(
                            text = "${r.tier} · axes ${r.passedAxes}/${r.totalAxes} · avg=${r.avgScore} · ${r.reason}",
                            color = CcTextSecondary,
                            fontSize = 11.sp,
                            fontFamily = FontFamily.Monospace
                        )
                    }
                    Spacer(modifier = Modifier.width(8.dp))
                    Text(
                        text = if (r.isFree) "\$0" else "PAID",
                        color = accent,
                        fontSize = 11.sp,
                        fontWeight = FontWeight.Bold,
                        fontFamily = FontFamily.Monospace
                    )
                }
            }
        }
    }
}

@Composable
private fun EvolutionLabSurfacePanel(snapshot: CommandCenterSnapshot) {
    val evo = snapshot.evolutionLab
    SectionCard(
        title = "6 · Evolution Lab",
        subtitle = "gate=${evo.promotionGate} · niches=${evo.occupiedNiches}/${evo.totalNiches} · qd_score=${evo.qdScore}"
    ) {
        Text(
            text = "Best elite: ${evo.bestId.ifBlank { "none" }} · coverage=${evo.coverage}",
            color = CcCyan,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace
        )
        Text(
            text = "World rules=${evo.worldRulesCount} · verified_exp=${evo.verifiedExperiencesCount} · friction=${evo.recentFrictionCount}",
            color = CcTextSecondary,
            fontSize = 12.sp,
            fontFamily = FontFamily.Monospace
        )
    }
}

@Composable
private fun PersonalMemorySurfacePanel(snapshot: CommandCenterSnapshot) {
    val pm = snapshot.personalMemory
    SectionCard(
        title = "7 · Personal Intelligence Memory",
        subtitle = "active=${pm.activeMemories}/${pm.totalMemories} · superseded=${pm.supersededMemories} · stale_summaries=${pm.staleSummariesCount}"
    ) {
        if (pm.durableConstraints.isEmpty()) {
            Text(
                text = if (pm.available) "No active durable constraints." else "Personal memory DB not initialized.",
                color = CcTextTertiary,
                fontSize = 12.sp
            )
        } else {
            pm.durableConstraints.forEach { c ->
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .clip(RoundedCornerShape(8.dp))
                        .background(CcSurface2)
                        .padding(10.dp)
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(
                            text = "${c.title} [${c.durability}]",
                            color = CcEmerald,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Bold
                        )
                        Text(c.content, color = CcTextSecondary, fontSize = 11.sp)
                    }
                }
            }
        }
    }
}
