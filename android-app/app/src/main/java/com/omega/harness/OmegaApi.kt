package com.omega.harness

import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import org.json.JSONArray
import org.json.JSONObject
import java.io.BufferedReader
import java.io.InputStreamReader
import java.io.OutputStreamWriter
import java.net.HttpURLConnection
import java.net.URL
import java.io.File

data class GitSummary(
    val repo: String = "Absolute-max",
    val branch: String = "main",
    val worktrees: Int = 1,
    val changedFiles: Int = 0,
    val added: Int = 0,
    val deleted: Int = 0,
)

data class DiffFileStat(
    val path: String,
    val added: Int,
    val deleted: Int,
)

data class DiffPayload(
    val summary: GitSummary,
    val files: List<DiffFileStat>,
    val diffText: String,
    val statusShort: String,
)

data class ControlPlaneStatus(
    val git: GitSummary,
    val providersReady: List<String>,
    val providersTotal: Int,
    val persistentEnabled: Boolean,
    val persistentGoal: String,
    val persistentThreadId: String,
)

data class ThreadSummary(
    val threadId: String,
    val count: Int,
)

data class ChatItem(
    val role: String,
    val model: String,
    val answer: String,
    val rationale: String = "",
    val falsificationTest: String = "",
    val wallMs: Double = 0.0,
    val toolCount: Int = 0,
    val auditorPassed: Boolean? = null,
    val vetoReasons: List<String> = emptyList(),
    val d2Summary: String = "",
    val error: String = "",
    val approvalPending: Boolean = false,
    val approvalDecision: String = "",
    val changedFiles: Int = 0,
    val added: Int = 0,
    val deleted: Int = 0,
)

data class TerminalEntry(
    val cmd: String,
    val rc: Int,
    val stdout: String,
    val stderr: String,
    val ms: Double,
)

object OmegaApi {
    private const val BASE_URL = "http://127.0.0.1:4444"

    var authToken: String? = null

    private fun loadToken(): String {
        authToken?.let { if (it.isNotBlank()) return it }
        System.getenv("OMEGA_DAEMON_TOKEN")?.let { if (it.isNotBlank()) return it }
        val file = System.getenv("OMEGA_DAEMON_TOKEN_FILE")?.let(::File)
            ?: File(System.getProperty("user.home"), ".antigem/state/omega_daemon_token")
        return if (file.isFile) file.readText().trim() else ""
    }

    private fun request(method: String, path: String, body: String? = null, timeoutMs: Int = 45_000): JSONObject {
        val conn = (URL("$BASE_URL$path").openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 5_000
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
            loadToken().let { token ->
                if (token.isNotBlank()) setRequestProperty("Authorization", "Bearer $token")
            }
            if (body != null) {
                doOutput = true
                setRequestProperty("Content-Type", "application/json; charset=utf-8")
            }
        }
        try {
            if (body != null) {
                OutputStreamWriter(conn.outputStream, Charsets.UTF_8).use { it.write(body) }
            }
            val stream = if (conn.responseCode in 200..299) conn.inputStream else conn.errorStream
            val text = BufferedReader(InputStreamReader(stream, Charsets.UTF_8)).use { it.readText() }
            return JSONObject(text)
        } finally {
            conn.disconnect()
        }
    }

    private fun parseGit(obj: JSONObject?): GitSummary {
        if (obj == null) return GitSummary()
        return GitSummary(
            repo = obj.optString("repo", "Absolute-max"),
            branch = obj.optString("branch", "main"),
            worktrees = obj.optInt("worktrees", 1),
            changedFiles = obj.optInt("changed_files", 0),
            added = obj.optInt("added", 0),
            deleted = obj.optInt("deleted", 0),
        )
    }

    suspend fun getStatus(): ControlPlaneStatus = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/status", timeoutMs = 8_000)
        val readyArr = root.optJSONArray("providers_ready")
        val ready = mutableListOf<String>()
        if (readyArr != null) {
            for (i in 0 until readyArr.length()) ready.add(readyArr.optString(i))
        }
        val pers = root.optJSONObject("persistent")
        ControlPlaneStatus(
            git = parseGit(root.optJSONObject("git")),
            providersReady = ready,
            providersTotal = root.optInt("providers_total", ready.size),
            persistentEnabled = pers?.optBoolean("enabled", false) == true,
            persistentGoal = pers?.optString("goal", "") ?: "",
            persistentThreadId = pers?.optString("thread_id", "") ?: "",
        )
    }

    suspend fun getThreads(): List<ThreadSummary> = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/threads", timeoutMs = 8_000)
        val arr = root.optJSONArray("threads") ?: return@withContext emptyList()
        List(arr.length()) { i ->
            val o = arr.getJSONObject(i)
            ThreadSummary(o.optString("thread_id", ""), o.optInt("count", 0))
        }
    }

    suspend fun getThreadEvents(threadId: String): List<ChatItem> = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/threads/$threadId", timeoutMs = 8_000)
        val arr = root.optJSONArray("events") ?: return@withContext emptyList()
        val items = mutableListOf<ChatItem>()
        for (i in 0 until arr.length()) {
            val ev = arr.getJSONObject(i)
            val role = ev.optString("role", "")
            val model = ev.optString("model", "")
            val payload = ev.optString("payload", "")
            if (role == "user" || role == "assistant") {
                items.add(ChatItem(role = role, model = model, answer = payload))
            }
        }
        items
    }

    suspend fun getDiff(): DiffPayload = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/diff", timeoutMs = 10_000)
        val fArr = root.optJSONArray("files")
        val files = mutableListOf<DiffFileStat>()
        if (fArr != null) {
            for (i in 0 until fArr.length()) {
                val f = fArr.getJSONObject(i)
                files.add(DiffFileStat(f.optString("path"), f.optInt("added"), f.optInt("deleted")))
            }
        }
        DiffPayload(
            summary = parseGit(root),
            files = files,
            diffText = root.optString("diff", ""),
            statusShort = root.optString("status_short", ""),
        )
    }

    suspend fun commitAll(message: String, paths: List<String>): Pair<Boolean, String> = withContext(Dispatchers.IO) {
        val payload = JSONObject()
            .put("message", message)
            .put("paths", JSONArray(paths))
        val res = request("POST", "/api/git/commit", body = payload.toString(), timeoutMs = 15_000)
        val ok = res.optBoolean("ok", false)
        val msg = if (ok) res.optString("stdout", "Committed") else res.optString("stderr", res.optString("error", "Commit failed"))
        ok to msg
    }

    suspend fun setPersistent(enabled: Boolean, goal: String, threadId: String): Boolean = withContext(Dispatchers.IO) {
        val payload = JSONObject()
            .put("enabled", enabled)
            .put("goal", goal)
            .put("thread_id", threadId)
        request("POST", "/api/persistent", body = payload.toString(), timeoutMs = 8_000).optBoolean("ok", false)
    }

    suspend fun runTerminal(cmd: String): TerminalEntry = withContext(Dispatchers.IO) {
        val payload = JSONObject().put("cmd", cmd)
        val res = request("POST", "/api/terminal", body = payload.toString(), timeoutMs = 35_000)
        TerminalEntry(
            cmd = cmd,
            rc = res.optInt("rc", if (res.optBoolean("ok")) 0 else 1),
            stdout = res.optString("stdout", ""),
            stderr = res.optString("stderr", res.optString("error", "")),
            ms = res.optDouble("ms", 0.0),
        )
    }

    suspend fun runHarness(
        goal: String,
        model: String,
        threadId: String?,
        permissionMode: String,
        interactionMode: String,
        enableDecision2Judge: Boolean,
        enforcedMode: Boolean,
    ): Pair<String, ChatItem> = withContext(Dispatchers.IO) {
        if (enforcedMode) {
            val payload = JSONObject()
                .put("target", goal)
                .put("goal", goal)
                .put("models", JSONArray(listOf(model, "gemini-3.5-flash-lite", "local_omega_llm").distinct()))
            val res = request("POST", "/api/think", body = payload.toString(), timeoutMs = 60_000)
            val sent = res.optJSONObject("stage3_minority_sentinel")
            val selected = sent?.optString("selected_answer", "") ?: ""
            val validVotes = res.optInt("valid_vote_count", 0)
            val totalTried = res.optInt("total_models_tried", 0)
            val item = ChatItem(
                role = "assistant",
                model = "enforced_think ($validVotes/$totalTried)",
                answer = if (selected.isNotBlank()) "Selected: $selected" else "All models vetoed by 4-Gate Auditor",
                rationale = "ReDNA goal-withheld divergence + WorldEvolver + 4-Gate Auditor + Minority Sentinel.",
                auditorPassed = validVotes > 0,
                vetoReasons = if (validVotes == 0) listOf("all_votes_vetoed") else emptyList(),
                approvalPending = validVotes == 0,
            )
            return@withContext (threadId ?: "enforced") to item
        }

        val payload = JSONObject().apply {
            put("goal", goal)
            put("model", model)
            if (!threadId.isNullOrBlank()) put("thread_id", threadId)
            put("permission_mode", permissionMode)
            put("interaction_mode", interactionMode)
            put("enable_decision2_judge", enableDecision2Judge)
            put("forbidden_terms", JSONArray(listOf("xhigh", "--fast")))
        }
        val res = request("POST", "/api/run", body = payload.toString(), timeoutMs = 45_000)
        val tid = res.optString("thread_id", threadId ?: "")
        val aud = res.optJSONObject("auditor")
        val vetoArr = aud?.optJSONArray("veto_reasons")
        val vetoes = mutableListOf<String>()
        if (vetoArr != null) {
            for (i in 0 until vetoArr.length()) vetoes.add(vetoArr.optString(i))
        }
        val d2 = res.optJSONObject("decision2_judge")
        val d2Summary = if (d2 != null && !d2.optBoolean("skipped", true)) {
            "Decision 2: ${d2.optInt("passed_count", 0)}/${d2.optInt("total_axes", 12)} axes"
        } else {
            ""
        }
        val git = parseGit(res.optJSONObject("git"))
        val toolsArr = res.optJSONArray("tool_results")
        val passed = aud?.optBoolean("passed", false)
        val item = ChatItem(
            role = "assistant",
            model = res.optString("model", model),
            answer = res.optString("answer", ""),
            rationale = res.optString("rationale", ""),
            falsificationTest = res.optString("falsification_test", ""),
            wallMs = res.optDouble("wall_ms", 0.0),
            toolCount = toolsArr?.length() ?: 0,
            auditorPassed = passed,
            vetoReasons = vetoes,
            d2Summary = d2Summary,
            error = res.optString("error", ""),
            approvalPending = (passed == false && res.optString("error", "").isBlank()),
            changedFiles = git.changedFiles,
            added = git.added,
            deleted = git.deleted,
        )
        tid to item
    }
}
