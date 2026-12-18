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

data class ProviderStatus(
    val name: String,
    val ready: Boolean,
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
    val auditorPassed: Boolean? = null,
    val vetoReasons: List<String> = emptyList(),
    val d2Summary: String = "",
    val error: String = "",
)

data class PtcTool(
    val tool: String,
    val args: Map<String, Any>,
)

object OmegaApi {
    private const val BASE_URL = "http://127.0.0.1:4444"

    private fun request(method: String, path: String, body: String? = null, timeoutMs: Int = 35_000): JSONObject {
        val conn = (URL("$BASE_URL$path").openConnection() as HttpURLConnection).apply {
            requestMethod = method
            connectTimeout = 5_000
            readTimeout = timeoutMs
            setRequestProperty("Accept", "application/json")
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

    suspend fun getProviders(): List<ProviderStatus> = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/providers", timeoutMs = 8_000)
        val provs = root.optJSONObject("providers") ?: return@withContext emptyList()
        val out = mutableListOf<ProviderStatus>()
        val keys = provs.keys()
        while (keys.hasNext()) {
            val k = keys.next()
            val obj = provs.optJSONObject(k)
            out.add(ProviderStatus(name = k, ready = obj?.optBoolean("ready", false) == true))
        }
        out.sortedByDescending { it.ready }
    }

    suspend fun getThreads(): List<ThreadSummary> = withContext(Dispatchers.IO) {
        val root = request("GET", "/api/threads", timeoutMs = 8_000)
        val arr = root.optJSONArray("threads") ?: return@withContext emptyList()
        List(arr.length()) { i ->
            val o = arr.getJSONObject(i)
            ThreadSummary(
                threadId = o.optString("thread_id", ""),
                count = o.optInt("count", 0),
            )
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

    suspend fun runHarness(
        goal: String,
        model: String,
        threadId: String?,
        permissionMode: String,
        enableDecision2Judge: Boolean,
        tools: List<PtcTool>,
    ): Pair<String, ChatItem> = withContext(Dispatchers.IO) {
        val payload = JSONObject().apply {
            put("goal", goal)
            put("model", model)
            if (!threadId.isNullOrBlank()) put("thread_id", threadId)
            put("permission_mode", permissionMode)
            put("enable_decision2_judge", enableDecision2Judge)
            if (tools.isNotEmpty()) {
                val arr = JSONArray()
                for (t in tools) {
                    val o = JSONObject()
                    o.put("tool", t.tool)
                    o.put("args", JSONObject(t.args))
                    arr.put(o)
                }
                put("tool_calls", arr)
            }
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
            "D2 ${d2.optInt("passed_count", 0)}/${d2.optInt("total_axes", 12)}"
        } else {
            ""
        }
        val item = ChatItem(
            role = "assistant",
            model = res.optString("model", model),
            answer = res.optString("answer", ""),
            rationale = res.optString("rationale", ""),
            falsificationTest = res.optString("falsification_test", ""),
            wallMs = res.optDouble("wall_ms", 0.0),
            auditorPassed = aud?.optBoolean("passed", false),
            vetoReasons = vetoes,
            d2Summary = d2Summary,
            error = res.optString("error", ""),
        )
        tid to item
    }
}
