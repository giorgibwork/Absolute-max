// Staged for debug/CI build in giorgibwork/antigem (never installed to physical phone without owner authorization).
package ai.antigem.data.intake

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull
import java.io.File

enum class SurfaceTab(val key: String, val label: String) {
    CONVERSATION("conversation", "Chat"),
    ACTIVE_MISSION("active_mission", "Mission"),
    EVIDENCE_INSPECTOR("evidence_inspector", "Evidence"),
    EXPERIMENT_COMPARISON("experiment_comparison", "Lab"),
    WORKFORCE("workforce", "Workforce"),
    EVOLUTION_LAB("evolution_lab", "Evolution"),
    PERSONAL_MEMORY("personal_memory", "Memory")
}

enum class ConnectionHealth {
    HEALTHY_ACTIVE,
    HEALTHY_IDLE,
    STALE_STATE,
    DISCONNECTED_OR_MISSING
}

data class CommandCenterEvent(
    val schemaVersion: Int = OmegaCommandCenterContract.SCHEMA_VERSION,
    val seq: Long = 0L,
    val snapshotSeq: Long = 0L,
    val ts: Double = 0.0,
    val eventType: String = "",
    val stateHash: String = "",
    val payloadSummary: String = ""
)

data class PendingApprovalItem(
    val approvalId: String = "",
    val missionId: String = "",
    val contractRev: Int = 0,
    val contractHash: String = "",
    val actionClass: String = "EXECUTION",
    val summary: String = "",
    val status: String = "PENDING"
)

data class ConversationSurface(
    val goal: String = "",
    val originalRequest: String = "",
    val domain: String = "general",
    val requestedMode: String = "unknown",
    val upgradedObjective: String = "",
    val authorizationStatus: String = "IDLE",
    val candidateMechanismsCount: Int = 0,
    val pendingSteers: Int = 0,
    val pendingFollowups: Int = 0,
    val lastSupervisorAction: String = "",
    val lastDiagnosis: String = ""
)

data class ActiveMissionSurface(
    val missionId: String = "",
    val goal: String = "",
    val domain: String = "general",
    val tier: Int = 0,
    val active: Boolean = false,
    val mode: String = "IDLE",
    val phase: String = "IDLE",
    val kernelState: String = "NONE",
    val passNum: Int = 0,
    val maxPasses: Int = 6,
    val budgetMinutes: Int = 60,
    val contractRev: Int = 0,
    val contractHash: String = "",
    val tasksTotal: Int = 0,
    val tasksCompleted: Int = 0,
    val tasksFailed: Int = 0,
    val eventChainValid: Boolean = false,
    val pendingApprovals: List<PendingApprovalItem> = emptyList(),
    val lastError: String = ""
)

data class EvidenceClaimSummary(
    val id: String = "",
    val claim: String = "",
    val command: String = "",
    val exitCode: Int? = null,
    val outputHash: String = ""
)

data class EvidenceInspectorSurface(
    val claimsCount: Int = 0,
    val sourceReceiptsCount: Int = 0,
    val independentClusters: Int = 0,
    val independentFamilies: Int = 0,
    val collapsedSyndicates: Int = 0,
    val vaultDocsCount: Int = 0,
    val recentClaims: List<EvidenceClaimSummary> = emptyList()
)

data class ExperimentRow(
    val experimentId: String = "",
    val hypothesis: String = "",
    val state: String = "UNKNOWN",
    val verdict: String = "",
    val completedTrials: Int = 0,
    val totalTrials: Int = 0,
    val interruptedDetected: Boolean = false
)

data class ExperimentComparisonSurface(
    val experimentsCount: Int = 0,
    val beliefsCount: Int = 0,
    val experiments: List<ExperimentRow> = emptyList()
)

data class WorkforceRouteRow(
    val providerId: String = "",
    val capabilityTier: String = "deterministic",
    val isFree: Boolean = true,
    val available: Boolean = false,
    val qualified: Boolean = false,
    val tier: String = "UNAVAILABLE",
    val passedAxes: Int = 0,
    val totalAxes: Int = 10,
    val avgScore: Double = 0.0,
    val reason: String = ""
)

data class WorkforceSurface(
    val maxSpendUsd: Double = 0.0,
    val routesCount: Int = 0,
    val qualifiedCount: Int = 0,
    val degradedCount: Int = 0,
    val unavailableCount: Int = 0,
    val checkpointsCount: Int = 0,
    val routes: List<WorkforceRouteRow> = emptyList()
)

data class EvolutionLabSurface(
    val promotionGate: String = "EVALUATOR_LOCKED",
    val occupiedNiches: Int = 0,
    val totalNiches: Int = 25,
    val coverage: Double = 0.0,
    val qdScore: Double = 0.0,
    val bestId: String = "",
    val worldRulesCount: Int = 0,
    val verifiedExperiencesCount: Int = 0,
    val recentFrictionCount: Int = 0
)

data class DurableConstraintRow(
    val memoryKey: String = "",
    val title: String = "",
    val content: String = "",
    val durability: String = "durable"
)

data class PersonalMemorySurface(
    val available: Boolean = false,
    val totalMemories: Int = 0,
    val activeMemories: Int = 0,
    val supersededMemories: Int = 0,
    val staleSummariesCount: Int = 0,
    val freshSummariesCount: Int = 0,
    val durableConstraints: List<DurableConstraintRow> = emptyList()
)

data class CommandCenterSnapshot(
    val schemaVersion: Int = OmegaCommandCenterContract.SCHEMA_VERSION,
    val seq: Long = 0L,
    val snapshotSeq: Long = 0L,
    val ts: Double = 0.0,
    val stateHash: String = "",
    val connectionHealth: ConnectionHealth = ConnectionHealth.DISCONNECTED_OR_MISSING,
    val staleAfterSec: Double = OmegaCommandCenterContract.DEFAULT_STALE_AFTER_SEC,
    val ageSeconds: Double? = null,
    val isStale: Boolean = true,
    val isMissing: Boolean = true,
    val healthReason: String = "persistent_state_missing_or_unreadable",
    val contractHash: String = "",
    val persistentState: PersistentState = PersistentState(),
    val conversation: ConversationSurface = ConversationSurface(),
    val activeMission: ActiveMissionSurface = ActiveMissionSurface(),
    val evidenceInspector: EvidenceInspectorSurface = EvidenceInspectorSurface(),
    val experimentComparison: ExperimentComparisonSurface = ExperimentComparisonSurface(),
    val workforce: WorkforceSurface = WorkforceSurface(),
    val evolutionLab: EvolutionLabSurface = EvolutionLabSurface(),
    val personalMemory: PersonalMemorySurface = PersonalMemorySurface()
) {
    val isHealthy: Boolean
        get() = connectionHealth == ConnectionHealth.HEALTHY_ACTIVE ||
            connectionHealth == ConnectionHealth.HEALTHY_IDLE
}

/**
 * Pure-JVM contract for OMEGA APEX Phase II Iteration 15 Command Center.
 * Extends OmegaPersistentContract without browser wrappers or android.* dependencies.
 */
object OmegaCommandCenterContract {
    const val SCHEMA_VERSION = 2
    const val DEFAULT_STALE_AFTER_SEC = 90.0
    const val STATUS_REJECTED_STALE_APPROVAL = "REJECTED_STALE_APPROVAL"

    private val activeModes = setOf(
        "ACTIVE",
        "RUNNING",
        "SLEEPING",
        "PAUSED",
        "WAITING_APPROVAL",
        "RECONCILING"
    )

    fun snapshotFile(paths: OmegaBridgePaths): File =
        File(paths.sharedRoot, "state/command_center_snapshot.json")

    fun canExecuteApproval(approvedHash: String, currentHash: String): Boolean {
        val a = approvedHash.trim()
        val c = currentHash.trim()
        return a.isNotEmpty() && c.isNotEmpty() && a == c
    }

    fun parseSnapshot(
        jsonText: String,
        nowEpochSec: Double,
        staleAfterSec: Double = DEFAULT_STALE_AFTER_SEC
    ): CommandCenterSnapshot {
        val threshold = staleAfterSec.coerceAtLeast(1.0)
        if (jsonText.isBlank()) {
            return CommandCenterSnapshot(
                connectionHealth = ConnectionHealth.DISCONNECTED_OR_MISSING,
                staleAfterSec = threshold,
                isStale = true,
                isMissing = true,
                healthReason = "empty_snapshot_payload"
            )
        }
        val obj = try {
            Json.parseToJsonElement(jsonText) as? JsonObject
        } catch (_: Exception) {
            null
        } ?: return CommandCenterSnapshot(
            connectionHealth = ConnectionHealth.DISCONNECTED_OR_MISSING,
            staleAfterSec = threshold,
            isStale = true,
            isMissing = true,
            healthReason = "invalid_snapshot_json"
        )

        val persistentState = OmegaPersistentContract.parseState(jsonText)
        val rawHealth = obj.str("connection_health")?.uppercase().orEmpty()
        val updatedTs = obj.dbl("updated_ts") ?: obj.dbl("updatedTs") ?: persistentState.updatedTs
        val ageSeconds = if (updatedTs > 0.0 && !updatedTs.isNaN() && !updatedTs.isInfinite()) {
            (nowEpochSec - updatedTs).coerceAtLeast(0.0)
        } else {
            null
        }

        // Hard lock: stale or missing state MUST NEVER resolve to HEALTHY_IDLE.
        val health: ConnectionHealth
        val isMissing: Boolean
        val isStale: Boolean
        val healthReason: String

        when {
            rawHealth == "DISCONNECTED_OR_MISSING" || updatedTs <= 0.0 || updatedTs.isNaN() || updatedTs.isInfinite() -> {
                health = ConnectionHealth.DISCONNECTED_OR_MISSING
                isMissing = true
                isStale = true
                healthReason = obj.str("health_reason") ?: "missing_or_disconnected_state"
            }
            rawHealth == "STALE_STATE" || (ageSeconds != null && ageSeconds > threshold) -> {
                health = ConnectionHealth.STALE_STATE
                isMissing = false
                isStale = true
                val ageTxt = ageSeconds?.toLong()?.toString() ?: "?"
                healthReason = obj.str("health_reason") ?: "state_stale_${ageTxt}s_gt_${threshold.toLong()}s"
            }
            persistentState.active || persistentState.mode.uppercase() in activeModes || rawHealth == "HEALTHY_ACTIVE" -> {
                health = ConnectionHealth.HEALTHY_ACTIVE
                isMissing = false
                isStale = false
                healthReason = obj.str("health_reason") ?: "fresh_active"
            }
            else -> {
                health = ConnectionHealth.HEALTHY_IDLE
                isMissing = false
                isStale = false
                healthReason = obj.str("health_reason") ?: "fresh_verified_idle"
            }
        }

        val surfaces = obj.obj("surfaces")
        val convObj = surfaces?.obj("conversation")
        val maxObj = convObj?.obj("maximizer")
        val conversation = ConversationSurface(
            goal = convObj?.str("goal") ?: persistentState.goal,
            originalRequest = convObj?.str("original_request") ?: persistentState.goal,
            domain = maxObj?.str("domain") ?: obj.str("domain") ?: "general",
            requestedMode = maxObj?.str("requested_mode") ?: "unknown",
            upgradedObjective = maxObj?.str("upgraded_objective") ?: "",
            authorizationStatus = maxObj?.str("authorization_status") ?: "IDLE",
            candidateMechanismsCount = maxObj?.int("candidate_mechanisms_count") ?: 0,
            pendingSteers = convObj?.int("pending_steers") ?: persistentState.pendingSteers,
            pendingFollowups = convObj?.int("pending_followups") ?: persistentState.pendingFollowups,
            lastSupervisorAction = convObj?.str("last_supervisor_action") ?: persistentState.lastSupervisorAction,
            lastDiagnosis = convObj?.str("last_diagnosis") ?: persistentState.lastDiagnosis
        )

        val amObj = surfaces?.obj("active_mission")
        val tasksObj = amObj?.obj("tasks_summary")
        val approvalsList = amObj?.arr("pending_approvals")?.mapNotNull { el ->
            val a = el as? JsonObject ?: return@mapNotNull null
            PendingApprovalItem(
                approvalId = a.str("approval_id") ?: "",
                missionId = a.str("mission_id") ?: "",
                contractRev = a.int("contract_rev") ?: 0,
                contractHash = a.str("contract_hash") ?: "",
                actionClass = a.str("action_class") ?: "EXECUTION",
                summary = a.str("summary") ?: "",
                status = a.str("status") ?: "PENDING"
            )
        } ?: emptyList()

        val contractHash = obj.str("contract_hash") ?: amObj?.str("contract_hash") ?: ""
        val activeMission = ActiveMissionSurface(
            missionId = amObj?.str("mission_id") ?: persistentState.missionId,
            goal = amObj?.str("goal") ?: persistentState.goal,
            domain = amObj?.str("domain") ?: conversation.domain,
            tier = amObj?.int("tier") ?: persistentState.tier,
            active = if (health == ConnectionHealth.HEALTHY_ACTIVE) (amObj?.bool("active") ?: persistentState.active) else false,
            mode = amObj?.str("mode") ?: persistentState.mode,
            phase = amObj?.str("phase") ?: persistentState.phase,
            kernelState = amObj?.str("kernel_state") ?: "NONE",
            passNum = amObj?.int("pass_num") ?: persistentState.passNum,
            maxPasses = amObj?.int("max_passes") ?: persistentState.maxPasses,
            budgetMinutes = amObj?.int("budget_minutes") ?: persistentState.budgetMinutes,
            contractRev = amObj?.int("contract_rev") ?: 0,
            contractHash = amObj?.str("contract_hash") ?: contractHash,
            tasksTotal = tasksObj?.int("total") ?: 0,
            tasksCompleted = tasksObj?.int("completed") ?: 0,
            tasksFailed = tasksObj?.int("failed") ?: 0,
            eventChainValid = amObj?.bool("event_chain_valid") ?: false,
            pendingApprovals = approvalsList,
            lastError = amObj?.str("last_error") ?: persistentState.lastError
        )

        val evObj = surfaces?.obj("evidence_inspector")
        val linObj = evObj?.obj("lineage")
        val vaultObj = evObj?.obj("vault")
        val recentClaims = evObj?.arr("claims")?.mapNotNull { el ->
            val c = el as? JsonObject ?: return@mapNotNull null
            EvidenceClaimSummary(
                id = c.str("id") ?: "",
                claim = c.str("claim") ?: "",
                command = c.str("command") ?: "",
                exitCode = c.int("exit_code") ?: c.int("exitCode"),
                outputHash = c.str("output_hash") ?: c.str("outputHash") ?: ""
            )
        } ?: emptyList()
        val evidenceInspector = EvidenceInspectorSurface(
            claimsCount = evObj?.int("claims_count") ?: recentClaims.size,
            sourceReceiptsCount = evObj?.int("source_receipts_count") ?: 0,
            independentClusters = linObj?.int("independent_clusters") ?: 0,
            independentFamilies = linObj?.int("independent_families") ?: 0,
            collapsedSyndicates = linObj?.int("collapsed_syndicates") ?: 0,
            vaultDocsCount = vaultObj?.int("docs") ?: 0,
            recentClaims = recentClaims
        )

        val expObj = surfaces?.obj("experiment_comparison")
        val expRows = expObj?.arr("experiments")?.mapNotNull { el ->
            val e = el as? JsonObject ?: return@mapNotNull null
            ExperimentRow(
                experimentId = e.str("experiment_id") ?: "",
                hypothesis = e.str("hypothesis") ?: "",
                state = e.str("state") ?: "UNKNOWN",
                verdict = e.str("verdict") ?: "",
                completedTrials = e.int("completed_trials") ?: 0,
                totalTrials = e.int("total_trials") ?: 0,
                interruptedDetected = e.bool("interrupted_detected") ?: false
            )
        } ?: emptyList()
        val experimentComparison = ExperimentComparisonSurface(
            experimentsCount = expObj?.int("experiments_count") ?: expRows.size,
            beliefsCount = expObj?.int("beliefs_count") ?: 0,
            experiments = expRows
        )

        val wfObj = surfaces?.obj("workforce")
        val wfRows = wfObj?.arr("routes")?.mapNotNull { el ->
            val r = el as? JsonObject ?: return@mapNotNull null
            WorkforceRouteRow(
                providerId = r.str("provider_id") ?: "",
                capabilityTier = r.str("capability_tier") ?: "deterministic",
                isFree = r.bool("is_free") ?: true,
                available = r.bool("available") ?: false,
                qualified = r.bool("qualified") ?: false,
                tier = r.str("tier") ?: "UNAVAILABLE",
                passedAxes = r.int("passed_axes") ?: 0,
                totalAxes = r.int("total_axes") ?: 10,
                avgScore = r.dbl("avg_score") ?: 0.0,
                reason = r.str("reason") ?: ""
            )
        } ?: emptyList()
        val workforce = WorkforceSurface(
            maxSpendUsd = wfObj?.dbl("max_spend_usd") ?: 0.0,
            routesCount = wfObj?.int("routes_count") ?: wfRows.size,
            qualifiedCount = wfObj?.int("qualified_count") ?: 0,
            degradedCount = wfObj?.int("degraded_count") ?: 0,
            unavailableCount = wfObj?.int("unavailable_count") ?: 0,
            checkpointsCount = wfObj?.int("checkpoints_count") ?: 0,
            routes = wfRows
        )

        val evoObj = surfaces?.obj("evolution_lab")
        val qdObj = evoObj?.obj("qd_archive")
        val evolutionLab = EvolutionLabSurface(
            promotionGate = evoObj?.str("promotion_gate") ?: "EVALUATOR_LOCKED",
            occupiedNiches = qdObj?.int("occupied_niches") ?: 0,
            totalNiches = qdObj?.int("total_niches") ?: 25,
            coverage = qdObj?.dbl("coverage") ?: 0.0,
            qdScore = qdObj?.dbl("qd_score") ?: 0.0,
            bestId = qdObj?.str("best_id") ?: "",
            worldRulesCount = evoObj?.int("world_rules_count") ?: 0,
            verifiedExperiencesCount = evoObj?.int("verified_experiences_count") ?: 0,
            recentFrictionCount = evoObj?.int("recent_friction_count") ?: 0
        )

        val pmObj = surfaces?.obj("personal_memory")
        val constraints = pmObj?.arr("durable_constraints")?.mapNotNull { el ->
            val m = el as? JsonObject ?: return@mapNotNull null
            DurableConstraintRow(
                memoryKey = m.str("memory_key") ?: "",
                title = m.str("title") ?: "",
                content = m.str("content") ?: "",
                durability = m.str("durability") ?: "durable"
            )
        } ?: emptyList()
        val personalMemory = PersonalMemorySurface(
            available = pmObj?.bool("available") ?: false,
            totalMemories = pmObj?.int("total_memories") ?: 0,
            activeMemories = pmObj?.int("active_memories") ?: 0,
            supersededMemories = pmObj?.int("superseded_memories") ?: 0,
            staleSummariesCount = pmObj?.int("stale_summaries_count") ?: 0,
            freshSummariesCount = pmObj?.int("fresh_summaries_count") ?: 0,
            durableConstraints = constraints
        )

        return CommandCenterSnapshot(
            schemaVersion = obj.int("schema_version") ?: SCHEMA_VERSION,
            seq = obj.lng("seq") ?: 0L,
            snapshotSeq = obj.lng("snapshot_seq") ?: 0L,
            ts = obj.dbl("ts") ?: 0.0,
            stateHash = obj.str("state_hash") ?: "",
            connectionHealth = health,
            staleAfterSec = threshold,
            ageSeconds = ageSeconds,
            isStale = isStale,
            isMissing = isMissing,
            healthReason = healthReason,
            contractHash = contractHash,
            persistentState = persistentState,
            conversation = conversation,
            activeMission = activeMission,
            evidenceInspector = evidenceInspector,
            experimentComparison = experimentComparison,
            workforce = workforce,
            evolutionLab = evolutionLab,
            personalMemory = personalMemory
        )
    }

    fun parseEventsSince(jsonText: String): List<CommandCenterEvent> {
        if (jsonText.isBlank()) return emptyList()
        val obj = try {
            Json.parseToJsonElement(jsonText) as? JsonObject
        } catch (_: Exception) {
            null
        } ?: return emptyList()
        val arr = obj.arr("events") ?: return emptyList()
        return arr.mapNotNull { el ->
            val ev = el as? JsonObject ?: return@mapNotNull null
            CommandCenterEvent(
                schemaVersion = ev.int("schema_version") ?: SCHEMA_VERSION,
                seq = ev.lng("seq") ?: 0L,
                snapshotSeq = ev.lng("snapshot_seq") ?: 0L,
                ts = ev.dbl("ts") ?: 0.0,
                eventType = ev.str("event_type") ?: "",
                stateHash = ev.str("state_hash") ?: "",
                payloadSummary = ev.obj("payload")?.toString() ?: ""
            )
        }
    }

    fun buildSnapshotCommand(paths: OmegaBridgePaths): String {
        val omegaHome = OmegaIntake.shellQuote(paths.sharedRoot.absolutePath)
        return "${OmegaPersistentContract.envPrefixWithState(paths)} python3 -m omega_core.antigem_command_center snapshot --omega-home $omegaHome"
    }

    fun buildEventsSinceCommand(paths: OmegaBridgePaths, lastSeq: Long): String {
        val omegaHome = OmegaIntake.shellQuote(paths.sharedRoot.absolutePath)
        return "${OmegaPersistentContract.envPrefixWithState(paths)} python3 -m omega_core.antigem_command_center events --since ${lastSeq.coerceAtLeast(0L)} --omega-home $omegaHome"
    }

    fun buildSubmitApprovalCommand(
        paths: OmegaBridgePaths,
        missionId: String,
        approvedHash: String,
        currentHash: String,
        decision: String = "APPROVED"
    ): String {
        val omegaHome = OmegaIntake.shellQuote(paths.sharedRoot.absolutePath)
        return "${OmegaPersistentContract.envPrefixWithState(paths)} python3 -m omega_core.antigem_command_center approve " +
            "--mission-id ${OmegaIntake.shellQuote(missionId)} " +
            "--approved-hash ${OmegaIntake.shellQuote(approvedHash)} " +
            "--current-hash ${OmegaIntake.shellQuote(currentHash)} " +
            "--decision ${OmegaIntake.shellQuote(decision)} " +
            "--omega-home $omegaHome"
    }

    private fun JsonObject.str(key: String): String? =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.contentOrNull

    private fun JsonObject.int(key: String): Int? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.let { it.intOrNull ?: it.doubleOrNull?.toInt() }

    private fun JsonObject.lng(key: String): Long? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.let { it.longOrNull ?: it.doubleOrNull?.toLong() }

    private fun JsonObject.dbl(key: String): Double? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.doubleOrNull

    private fun JsonObject.bool(key: String): Boolean? =
        (this[key] as? JsonPrimitive)?.takeIf { !it.isString }?.booleanOrNull

    private fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject

    private fun JsonObject.arr(key: String): JsonArray? = this[key] as? JsonArray
}
