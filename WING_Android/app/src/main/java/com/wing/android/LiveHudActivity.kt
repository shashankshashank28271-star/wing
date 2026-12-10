package com.wing.android

import android.app.Activity
import android.graphics.Color
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.LinearLayout
import android.widget.TextView
import androidx.swiperefreshlayout.widget.SwipeRefreshLayout
import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicBoolean

class LiveHudActivity : Activity() {
    private val worker = Executors.newSingleThreadExecutor()
    private val handler = Handler(Looper.getMainLooper())
    private val checking = AtomicBoolean(false)
    private lateinit var webView: WebView
    private lateinit var swipeRefresh: SwipeRefreshLayout
    private lateinit var status: TextView
    private var activeServer: String? = null
    private var activeVersion: String? = null
    private var pageLoaded = false

    private val refreshTask = object : Runnable {
        override fun run() {
            refreshSource(force = false)
            handler.postDelayed(this, REFRESH_INTERVAL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.rgb(4, 15, 21))
        }
        status = TextView(this).apply {
            text = "WING LIVE HUD  •  CHECKING USB / WI-FI"
            gravity = Gravity.CENTER_VERTICAL
            setPadding(20, 0, 20, 0)
            setTextColor(Color.rgb(0, 238, 216))
            textSize = 12f
            setBackgroundColor(Color.rgb(10, 29, 37))
        }
        root.addView(status, LinearLayout.LayoutParams(-1, dp(42)))

        swipeRefresh = SwipeRefreshLayout(this).apply {
            setColorSchemeColors(Color.rgb(0, 238, 216))
            setOnRefreshListener { refreshSource(force = true) }
        }
        webView = WebView(this).apply {
            settings.javaScriptEnabled = true
            settings.domStorageEnabled = true
            settings.cacheMode = WebSettings.LOAD_NO_CACHE
            webViewClient = WebViewClient()
            overScrollMode = WebView.OVER_SCROLL_NEVER
        }
        swipeRefresh.addView(webView)
        root.addView(swipeRefresh, LinearLayout.LayoutParams(-1, 0, 1f))
        setContentView(root)
        showOfflinePage()
        refreshSource(force = true)
    }

    override fun onResume() {
        super.onResume()
        handler.removeCallbacks(refreshTask)
        handler.post(refreshTask)
    }

    override fun onPause() {
        handler.removeCallbacks(refreshTask)
        super.onPause()
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        webView.stopLoading()
        webView.destroy()
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun refreshSource(force: Boolean) {
        if (!checking.compareAndSet(false, true)) return
        swipeRefresh.isRefreshing = true
        worker.execute {
            val reachable = serverCandidates().firstNotNullOfOrNull { base ->
                val version = fetchVersion(base)
                if (version == null) null else base to version
            }
            runOnUiThread {
                checking.set(false)
                swipeRefresh.isRefreshing = false
                if (reachable == null) {
                    activeServer = null
                    activeVersion = null
                    status.text = "OFFLINE  •  CONNECT USB OR WI-FI, OR USE THE NATIVE QUEUE"
                    if (pageLoaded) showOfflinePage()
                    return@runOnUiThread
                }

                val (base, version) = reachable
                status.text = "LIVE  •  ${if (base == USB_SERVER) "USB ADB" else "WI-FI / LAN"}  •  AUTO-SYNC"
                if (force || !pageLoaded || activeServer != base || activeVersion != version) {
                    activeServer = base
                    activeVersion = version
                    pageLoaded = true
                    webView.clearCache(true)
                    webView.loadUrl("$base/")
                }
            }
        }
    }

    private fun serverCandidates(): List<String> {
        val saved = getSharedPreferences(PREFERENCES, MODE_PRIVATE)
            .getString(KEY_SERVER, "")
            .orEmpty()
            .trim()
            .trimEnd('/')
            .let { value ->
                when {
                    value.isBlank() -> ""
                    value.startsWith("http://", true) || value.startsWith("https://", true) -> value
                    else -> "http://$value"
                }
            }
        return listOf(USB_SERVER, saved).filter { it.isNotBlank() }.distinct()
    }

    private fun fetchVersion(base: String): String? {
        var connection: HttpURLConnection? = null
        return try {
            connection = (URL("$base/api/version").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = PROBE_TIMEOUT_MS
                readTimeout = PROBE_TIMEOUT_MS
                setRequestProperty("Cache-Control", "no-cache")
            }
            if (connection.responseCode !in 200..299) return null
            val body = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
            JSONObject(body).optString("version").takeIf { it.isNotBlank() }
        } catch (_: Exception) {
            null
        } finally {
            connection?.disconnect()
        }
    }

    private fun showOfflinePage() {
        pageLoaded = false
        webView.loadDataWithBaseURL(
            "https://wing-offline.invalid/",
            """
                <!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
                <style>
                body{margin:0;background:#040f15;color:#dff8fa;font:16px sans-serif;display:grid;
                min-height:90vh;place-items:center;text-align:center}
                main{max-width:28rem;padding:2rem}h1{color:#00eed8;letter-spacing:.2em}
                p{line-height:1.6;color:#9ebdc4}
                </style><main><h1>WING OFFLINE</h1>
                <p>No USB reverse tunnel or saved Wi-Fi server is reachable. Return to the native
                WING screen for local status, quick actions, and queued commands.</p>
                <p>Swipe down to retry the connection.</p></main>
            """.trimIndent(),
            "text/html",
            "UTF-8",
            null,
        )
    }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        private const val PREFERENCES = "wing_phone_preferences"
        private const val KEY_SERVER = "server"
        private const val USB_SERVER = "http://127.0.0.1:8000"
        private const val PROBE_TIMEOUT_MS = 1_200
        private const val REFRESH_INTERVAL_MS = 4_000L
    }
}
