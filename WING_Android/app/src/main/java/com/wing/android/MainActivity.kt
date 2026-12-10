package com.wing.android

import android.Manifest
import android.app.Activity
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.speech.RecognizerIntent
import android.speech.tts.TextToSpeech
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import android.view.Gravity
import android.view.View
import android.view.inputmethod.EditorInfo
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import org.json.JSONObject
import org.json.JSONArray
import java.net.HttpURLConnection
import java.net.URL
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

class MainActivity : Activity(), TextToSpeech.OnInitListener {
    private enum class Mode { ONLINE, OFFLINE, HYBRID }

    private val backgroundColor = Color.rgb(4, 15, 21)
    private val panelColor = Color.rgb(10, 29, 37)
    private val cyan = Color.rgb(0, 238, 216)
    private val blue = Color.rgb(13, 184, 211)
    private val white = Color.rgb(224, 245, 248)
    private val muted = Color.rgb(125, 163, 173)
    private val worker = Executors.newSingleThreadExecutor()
    private lateinit var preferences: SharedPreferences
    private lateinit var transcript: LinearLayout
    private lateinit var transcriptScroll: ScrollView
    private lateinit var input: EditText
    private lateinit var serverInput: EditText
    private lateinit var tokenInput: EditText
    private lateinit var statusLabel: TextView
    private lateinit var modeButtons: Map<Mode, TextView>
    private lateinit var settingsPanel: LinearLayout
    private var mode = Mode.HYBRID
    private var tts: TextToSpeech? = null
    private var ttsReady = false
    private var pendingSpeech = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        window.statusBarColor = backgroundColor
        window.navigationBarColor = backgroundColor
        preferences = getSharedPreferences("wing_phone_preferences", MODE_PRIVATE)
        mode = runCatching { Mode.valueOf(preferences.getString(KEY_MODE, "HYBRID") ?: "HYBRID") }
            .getOrDefault(Mode.HYBRID)
        tts = TextToSpeech(this, this)
        buildInterface()
        addMessage("WING", "Mobile link ready. Choose a mode, then send a command or use voice input.", cyan)
        refreshModeUi()
        updateStatus("LINK STANDBY", false)
        syncModeToServer(mode)
    }

    private fun buildInterface() {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(18), dp(12), dp(18), dp(12))
            setBackgroundColor(backgroundColor)
        }

        val header = LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            orientation = LinearLayout.HORIZONTAL
        }
        val brand = TextView(this).apply {
            text = "WING"
            textSize = 29f
            letterSpacing = 0.18f
            typeface = Typeface.create("sans-serif-condensed", Typeface.BOLD)
            setTextColor(cyan)
        }
        val subtitle = TextView(this).apply {
            text = "  //  MOBILE LINK"
            textSize = 11f
            letterSpacing = 0.12f
            typeface = Typeface.MONOSPACE
            setTextColor(muted)
        }
        header.addView(brand)
        header.addView(subtitle)
        statusLabel = TextView(this).apply {
            textSize = 10f
            letterSpacing = 0.08f
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            typeface = Typeface.MONOSPACE
            setTextColor(blue)
        }
        header.addView(statusLabel, LinearLayout.LayoutParams(0, dp(36), 1f))
        root.addView(header, LinearLayout.LayoutParams(-1, dp(42)))

        root.addView(label("CONTROL MODE"), LinearLayout.LayoutParams(-1, dp(24)))
        val modes = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            setPadding(dp(4), dp(4), dp(4), dp(4))
            background = rounded(panelColor, 14)
        }
        val modeMap = linkedMapOf<Mode, TextView>()
        Mode.values().forEach { value ->
            val chip = TextView(this).apply {
                text = value.name
                gravity = Gravity.CENTER
                textSize = 11f
                letterSpacing = 0.06f
                typeface = Typeface.MONOSPACE
                setOnClickListener {
                    mode = value
                    preferences.edit().putString(KEY_MODE, value.name).apply()
                    refreshModeUi()
                    updateStatus("${value.name} MODE", value != Mode.OFFLINE)
                    syncModeToServer(value)
                }
            }
            modes.addView(chip, LinearLayout.LayoutParams(0, dp(38), 1f))
            modeMap[value] = chip
        }
        modeButtons = modeMap
        root.addView(modes, LinearLayout.LayoutParams(-1, dp(48)))

        root.addView(label("COMMAND STREAM"), LinearLayout.LayoutParams(-1, dp(28)))
        transcriptScroll = ScrollView(this).apply {
            isFillViewport = true
            clipToPadding = false
            setPadding(0, dp(4), 0, dp(8))
            background = rounded(panelColor, 16, stroke = Color.rgb(19, 62, 72))
        }
        transcript = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(13), dp(12), dp(13), dp(12))
        }
        transcriptScroll.addView(transcript)
        root.addView(transcriptScroll, LinearLayout.LayoutParams(-1, 0, 1f).apply {
            weight = 1f
        })

        root.addView(label("QUICK ACTIONS"), LinearLayout.LayoutParams(-1, dp(28)))
        val actionRows = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        listOf(
            listOf("WHATSAPP", "Open WhatsApp"),
            listOf("BRAVE", "Open Brave"),
            listOf("YOUTUBE", "Open YouTube"),
            listOf("SYSTEM STATUS", "System Status")
        ).chunked(2).forEach { rowActions ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            rowActions.forEach { action ->
                val button = hudButton(action[0], cyan)
                button.setOnClickListener { dispatchCommand(action[1]) }
                row.addView(button, LinearLayout.LayoutParams(0, dp(43), 1f).apply {
                    setMargins(dp(3), dp(3), dp(3), dp(3))
                })
            }
            actionRows.addView(row)
        }
        root.addView(actionRows, LinearLayout.LayoutParams(-1, dp(100)))

        val composer = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.CENTER_VERTICAL
        }
        input = EditText(this).apply {
            hint = "Enter a command…"
            setHintTextColor(muted)
            setTextColor(white)
            textSize = 15f
            maxLines = 1
            setHorizontallyScrolling(true)
            imeOptions = EditorInfo.IME_ACTION_SEND
            setPadding(dp(13), 0, dp(8), 0)
            background = rounded(panelColor, 12, stroke = Color.rgb(23, 80, 90))
            setOnEditorActionListener { _, actionId, _ ->
                if (actionId == EditorInfo.IME_ACTION_SEND) {
                    sendTypedCommand()
                    true
                } else false
            }
        }
        composer.addView(input, LinearLayout.LayoutParams(0, dp(48), 1f).apply {
            setMargins(0, 0, dp(6), 0)
        })
        val voiceButton = hudButton("MIC", blue).apply {
            setOnClickListener { requestVoiceInput() }
        }
        composer.addView(voiceButton, LinearLayout.LayoutParams(dp(54), dp(48)).apply {
            setMargins(0, 0, dp(6), 0)
        })
        val sendButton = hudButton("SEND", cyan).apply {
            setOnClickListener { sendTypedCommand() }
        }
        composer.addView(sendButton, LinearLayout.LayoutParams(dp(68), dp(48)))
        root.addView(composer, LinearLayout.LayoutParams(-1, dp(54)))

        root.addView(hudButton("OPEN LIVE LAPTOP HUD  ↻", cyan).apply {
            setOnClickListener {
                startActivity(Intent(this@MainActivity, LiveHudActivity::class.java))
            }
        }, LinearLayout.LayoutParams(-1, dp(40)).apply {
            setMargins(0, dp(4), 0, dp(2))
        })

        val settingsToggle = TextView(this).apply {
            text = "▸  SERVER & TOKEN PREFERENCES"
            textSize = 11f
            letterSpacing = 0.08f
            typeface = Typeface.MONOSPACE
            setTextColor(muted)
            gravity = Gravity.CENTER_VERTICAL
            setOnClickListener {
                val opening = settingsPanel.visibility != View.VISIBLE
                settingsPanel.visibility = if (opening) View.VISIBLE else View.GONE
                text = if (opening) "▾  SERVER & TOKEN PREFERENCES" else "▸  SERVER & TOKEN PREFERENCES"
            }
        }
        root.addView(settingsToggle, LinearLayout.LayoutParams(-1, dp(38)))
        settingsPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(11), dp(8), dp(11), dp(10))
            background = rounded(panelColor, 14, stroke = Color.rgb(19, 62, 72))
        }
        serverInput = EditText(this).apply {
            hint = "Server URL  (e.g. http://192.168.1.20:8000)"
            setText(preferences.getString(KEY_SERVER, ""))
            setHintTextColor(muted)
            setTextColor(white)
            textSize = 13f
            maxLines = 1
            setHorizontallyScrolling(true)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_URI
            setPadding(dp(10), 0, dp(10), 0)
            background = rounded(backgroundColor, 10, stroke = Color.rgb(23, 80, 90))
        }
        settingsPanel.addView(serverInput, LinearLayout.LayoutParams(-1, dp(44)))
        tokenInput = EditText(this).apply {
            hint = if (hasSavedToken()) "Bearer token (saved encrypted; blank keeps it)" else "Bearer token (not stored until saved)"
            setHintTextColor(muted)
            setTextColor(white)
            textSize = 13f
            maxLines = 1
            setHorizontallyScrolling(true)
            inputType = android.text.InputType.TYPE_CLASS_TEXT or android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
            setPadding(dp(10), 0, dp(10), 0)
            background = rounded(backgroundColor, 10, stroke = Color.rgb(23, 80, 90))
        }
        settingsPanel.addView(tokenInput, LinearLayout.LayoutParams(-1, dp(44)).apply {
            setMargins(0, dp(7), 0, 0)
        })
        val settingsActions = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL
        }
        val save = hudButton("SAVE", cyan).apply {
            setOnClickListener { savePreferences() }
        }
        settingsActions.addView(save, LinearLayout.LayoutParams(0, dp(40), 1f).apply {
            setMargins(0, dp(7), dp(5), 0)
        })
        val clear = hudButton("CLEAR TOKEN", blue).apply {
            setOnClickListener { clearToken() }
        }
        settingsActions.addView(clear, LinearLayout.LayoutParams(0, dp(40), 1f).apply {
            setMargins(dp(5), dp(7), 0, 0)
        })
        settingsPanel.addView(settingsActions)
        root.addView(settingsPanel, LinearLayout.LayoutParams(-1, -2))

        setContentView(root)
    }

    private fun label(text: String): TextView = TextView(this).apply {
        this.text = text
        textSize = 10f
        letterSpacing = 0.14f
        typeface = Typeface.MONOSPACE
        gravity = Gravity.CENTER_VERTICAL
        setTextColor(muted)
    }

    private fun hudButton(text: String, edge: Int): TextView = TextView(this).apply {
        this.text = text
        gravity = Gravity.CENTER
        textSize = 10f
        letterSpacing = 0.05f
        typeface = Typeface.create("sans-serif-medium", Typeface.BOLD)
        setTextColor(edge)
        background = rounded(panelColor, 11, stroke = edge)
        isClickable = true
        isFocusable = true
    }

    private fun addMessage(author: String, message: String, color: Int) {
        val line = TextView(this).apply {
            text = "$author  /  $message"
            textSize = 13f
            setTextColor(if (author == "YOU") white else color)
            setLineSpacing(dp(2).toFloat(), 1f)
            setPadding(0, dp(4), 0, dp(9))
        }
        transcript.addView(line)
        transcriptScroll.post { transcriptScroll.fullScroll(View.FOCUS_DOWN) }
    }

    private fun refreshModeUi() {
        modeButtons.forEach { (value, view) ->
            val active = mode == value
            val color = when (value) {
                Mode.OFFLINE -> blue
                else -> cyan
            }
            view.setTextColor(if (active) backgroundColor else color)
            view.background = rounded(if (active) color else Color.TRANSPARENT, 10, stroke = color)
        }
    }

    private fun updateStatus(text: String, connected: Boolean) {
        statusLabel.text = "● $text"
        statusLabel.setTextColor(if (connected) cyan else muted)
    }

    private fun sendTypedCommand() {
        val command = input.text.toString().trim()
        if (command.isEmpty()) return
        input.setText("")
        dispatchCommand(command)
    }

    private fun dispatchCommand(command: String) {
        addMessage("YOU", command, white)
        sendToServer(command)
    }

    private fun syncModeToServer(selectedMode: Mode) {
        worker.execute {
            var connection: HttpURLConnection? = null
            try {
                val server = findReachableServer() ?: return@execute
                connection = (URL("$server/api/mode").openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    connectTimeout = 3_000
                    readTimeout = 3_000
                    doOutput = true
                    setRequestProperty("Content-Type", "application/json; charset=utf-8")
                }
                val payload = JSONObject().put("mode", selectedMode.name.lowercase(Locale.ROOT)).toString()
                    .toByteArray(StandardCharsets.UTF_8)
                connection.outputStream.use { it.write(payload) }
                val responseCode = connection.responseCode
                if (responseCode !in 200..299) {
                    throw IllegalStateException("WING mode endpoint returned HTTP $responseCode")
                }
            } catch (error: Exception) {
                runOnUiThread {
                    updateStatus("MODE NOT SYNCED", false)
                    addMessage("LINK", error.message ?: "Could not sync mode to WING.", muted)
                }
            } finally {
                connection?.disconnect()
            }
        }
    }

    private fun sendToServer(command: String) {
        val token = decryptToken()
        if (token.isBlank()) {
            updateStatus("OFFLINE QUEUED", false)
            handleLocally(command)
            return
        }
        updateStatus("PROBING USB / LAN", false)
        worker.execute {
            var postAttempted = false
            try {
                val server = findReachableServer()
                if (server == null) {
                    runOnUiThread {
                        updateStatus("OFFLINE QUEUED", false)
                        handleLocally(command)
                    }
                    return@execute
                }
                flushQueuedCommands(server, token)
                postAttempted = true
                val response = postCommand(server, token, command)
                val reply = response.optString("reply").ifBlank { "WING received the command." }
                val language = response.optString("language", "en")
                runOnUiThread {
                    updateStatus("WING ONLINE", true)
                    showReply(reply, true, language)
                }
            } catch (error: Exception) {
                val reason = error.message ?: "Connection failed"
                runOnUiThread {
                    if (postAttempted) {
                        updateStatus("DELIVERY UNCERTAIN", false)
                        showReply("WING connection dropped while processing this command. It was not queued again to prevent duplicate execution.", false)
                    } else {
                        updateStatus("OFFLINE QUEUED", false)
                        addMessage("LINK", "$reason — command saved for reconnection.", muted)
                        handleLocally(command)
                    }
                }
            }
        }
    }

    private fun serverCandidates(): List<String> {
        val saved = normalizeServer(preferences.getString(KEY_SERVER, "") ?: "")
        return listOf("http://127.0.0.1:8000", saved)
            .filter { it.isNotBlank() }
            .distinct()
    }

    private fun findReachableServer(): String? {
        for (server in serverCandidates()) {
            var connection: HttpURLConnection? = null
            try {
                connection = (URL("$server/health").openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    connectTimeout = 1_500
                    readTimeout = 1_500
                }
                if (connection.responseCode in 200..299) return server
            } catch (_: Exception) {
                // Try the next configured transport before using the offline queue.
            } finally {
                connection?.disconnect()
            }
        }
        return null
    }

    private fun postCommand(server: String, token: String, command: String): JSONObject {
        val connection = (URL("$server/api/phone/command").openConnection() as HttpURLConnection).apply {
            requestMethod = "POST"
            connectTimeout = 5_000
            readTimeout = 120_000
            doOutput = true
            setRequestProperty("Content-Type", "application/json; charset=utf-8")
            setRequestProperty("Accept", "application/json")
            setRequestProperty("Authorization", "Bearer $token")
        }
        try {
            val payload = JSONObject().put("message", command).toString()
                .toByteArray(StandardCharsets.UTF_8)
            connection.outputStream.use { it.write(payload) }
            val responseCode = connection.responseCode
            val bodyStream = if (responseCode in 200..299) connection.inputStream else connection.errorStream
            val body = bodyStream?.bufferedReader(StandardCharsets.UTF_8)?.use { it.readText() }.orEmpty()
            if (responseCode !in 200..299) {
                throw IllegalStateException("WING returned HTTP $responseCode")
            }
            return JSONObject(body)
        } finally {
            connection.disconnect()
        }
    }

    private fun flushQueuedCommands(server: String, token: String) {
        val queue = try {
            JSONArray(preferences.getString(KEY_OFFLINE_QUEUE, "[]") ?: "[]")
        } catch (_: Exception) {
            JSONArray()
        }
        if (queue.length() == 0) return
        val remaining = JSONArray()
        for (index in 0 until queue.length()) {
            val command = queue.optString(index)
            if (command.isBlank()) continue
            try {
                val response = postCommand(server, token, command)
                val reply = response.optString("reply").ifBlank { "Command completed." }
                runOnUiThread { showReply("Queued: $reply", true, response.optString("language", "en")) }
            } catch (_: Exception) {
                for (pending in index until queue.length()) {
                    remaining.put(queue.optString(pending))
                }
                break
            }
        }
        preferences.edit().putString(KEY_OFFLINE_QUEUE, remaining.toString()).apply()
    }

    private fun normalizeServer(raw: String): String {
        var value = raw.trim().trimEnd('/')
        if (value.isBlank()) return ""
        if (!value.startsWith("http://", true) && !value.startsWith("https://", true)) {
            value = "http://$value"
        }
        return value
    }

    private fun handleLocally(command: String, queueUnsupported: Boolean = true) {
        val normalized = command.lowercase(Locale.ROOT)
        when {
            normalized.startsWith("open whatsapp") || normalized.startsWith("launch whatsapp") ->
                launchPackage("com.whatsapp", "WhatsApp")
            normalized.startsWith("open brave") || normalized.startsWith("launch brave") ->
                launchPackage("com.brave.browser", "Brave")
            normalized.startsWith("open youtube") || normalized.startsWith("launch youtube") ->
                launchPackage("com.google.android.youtube", "YouTube")
            normalized.contains("system status") || normalized == "system" ||
                normalized.contains("battery status") ->
                showReply(localSystemStatus(), true)
            normalized == "time" || normalized.contains("what time") ->
                showReply("It is ${SimpleDateFormat("h:mm a", Locale.getDefault()).format(Date())}.", true)
            normalized == "date" || normalized.contains("what date") || normalized.contains("today's date") ->
                showReply("Today is ${SimpleDateFormat("EEEE, d MMMM yyyy", Locale.getDefault()).format(Date())}.", true)
            normalized == "help" || normalized.contains("what can you do") ->
                showReply("Offline I can report device status, time and date, open installed quick-action apps, and queue commands for WING.", true)
            else -> {
                if (queueUnsupported) enqueueOfflineCommand(command)
                val count = offlineQueueSize()
                showReply("No USB or Wi-Fi link. Command queued for WING ($count pending).", false)
            }
        }
    }

    private fun enqueueOfflineCommand(command: String) {
        val queue = try {
            JSONArray(preferences.getString(KEY_OFFLINE_QUEUE, "[]") ?: "[]")
        } catch (_: Exception) {
            JSONArray()
        }
        queue.put(command)
        preferences.edit().putString(KEY_OFFLINE_QUEUE, queue.toString()).apply()
    }

    private fun offlineQueueSize(): Int = try {
        JSONArray(preferences.getString(KEY_OFFLINE_QUEUE, "[]") ?: "[]").length()
    } catch (_: Exception) {
        0
    }

    private fun launchPackage(packageName: String, displayName: String) {
        val launchIntent = packageManager.getLaunchIntentForPackage(packageName)
        if (launchIntent == null) {
            showReply("$displayName is not installed on this device.", false)
            return
        }
        try {
            startActivity(launchIntent)
            showReply("Opening $displayName.", true)
        } catch (_: Exception) {
            showReply("Android could not open $displayName.", false)
        }
    }

    private fun localSystemStatus(): String {
        val battery = registerReceiver(null, android.content.IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
        val percent = if (level >= 0 && scale > 0) "${level * 100 / scale}%" else "unknown"
        val network = getSystemService(CONNECTIVITY_SERVICE) as ConnectivityManager
        val active = network.activeNetwork
        val capabilities = active?.let { network.getNetworkCapabilities(it) }
        val connection = when {
            capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) == true -> "Wi-Fi"
            capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) == true -> "mobile data"
            capabilities?.hasTransport(NetworkCapabilities.TRANSPORT_ETHERNET) == true -> "Ethernet"
            else -> "offline"
        }
        return "Android ${Build.VERSION.RELEASE} • battery $percent • $connection"
    }

    private fun showReply(message: String, speak: Boolean, language: String = "en") {
        addMessage("WING", message, cyan)
        if (speak && ttsReady) {
            val locale = when (language.lowercase(Locale.ROOT).substringBefore('-')) {
                "hi" -> Locale("hi", "IN")
                "es" -> Locale("es", "ES")
                "fr" -> Locale.FRENCH
                else -> Locale.ENGLISH
            }
            if ((tts?.isLanguageAvailable(locale) ?: TextToSpeech.LANG_NOT_SUPPORTED) >= TextToSpeech.LANG_AVAILABLE) {
                tts?.language = locale
            }
            tts?.speak(message, TextToSpeech.QUEUE_FLUSH, null, "wing_reply")
        }
    }

    private fun requestVoiceInput() {
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            pendingSpeech = true
            requestPermissions(arrayOf(Manifest.permission.RECORD_AUDIO), REQUEST_AUDIO)
            return
        }
        launchSpeechRecognizer()
    }

    private fun launchSpeechRecognizer() {
        try {
            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, Locale.getDefault().toLanguageTag())
                putExtra(RecognizerIntent.EXTRA_PROMPT, "Speak a command for WING")
            }
            startActivityForResult(intent, REQUEST_SPEECH)
        } catch (_: Exception) {
            showReply("Speech recognition is not available on this device.", false)
        }
    }

    @Deprecated("Deprecated in Android API; retained for platform speech-recognizer compatibility.")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (requestCode == REQUEST_SPEECH && resultCode == RESULT_OK) {
            val spoken = data?.getStringArrayListExtra(RecognizerIntent.EXTRA_RESULTS)?.firstOrNull()
            if (!spoken.isNullOrBlank()) dispatchCommand(spoken)
        }
    }

    override fun onRequestPermissionsResult(
        requestCode: Int,
        permissions: Array<out String>,
        grantResults: IntArray
    ) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults)
        if (requestCode == REQUEST_AUDIO) {
            if (grantResults.firstOrNull() == PackageManager.PERMISSION_GRANTED && pendingSpeech) {
                pendingSpeech = false
                launchSpeechRecognizer()
            } else {
                pendingSpeech = false
                showReply("Microphone permission is needed for speech input.", false)
            }
        }
    }

    private fun savePreferences() {
        val server = serverInput.text.toString().trim().trimEnd('/')
        if (server.isNotEmpty()) preferences.edit().putString(KEY_SERVER, server).apply()
        val replacement = tokenInput.text.toString()
        if (replacement.isNotBlank()) {
            try {
                encryptAndSaveToken(replacement)
                tokenInput.text.clear()
                tokenInput.hint = "Bearer token (saved encrypted; blank keeps it)"
            } catch (error: Exception) {
                showReply("Could not securely save the token: ${error.message}", false)
                return
            }
        }
        showReply("Preferences saved. The bearer token is encrypted with Android Keystore.", false)
    }

    private fun clearToken() {
        preferences.edit().remove(KEY_TOKEN_CIPHER).remove(KEY_TOKEN_IV).apply()
        tokenInput.text.clear()
        tokenInput.hint = "Bearer token (not stored until saved)"
        showReply("Saved bearer token cleared.", false)
    }

    private fun hasSavedToken(): Boolean =
        preferences.contains(KEY_TOKEN_CIPHER) && preferences.contains(KEY_TOKEN_IV)

    private fun encryptAndSaveToken(token: String) {
        val cipher = Cipher.getInstance("AES/GCM/NoPadding")
        cipher.init(Cipher.ENCRYPT_MODE, tokenKey())
        val encrypted = cipher.doFinal(token.toByteArray(StandardCharsets.UTF_8))
        preferences.edit()
            .putString(KEY_TOKEN_IV, Base64.encodeToString(cipher.iv, Base64.NO_WRAP))
            .putString(KEY_TOKEN_CIPHER, Base64.encodeToString(encrypted, Base64.NO_WRAP))
            .apply()
    }

    private fun decryptToken(): String {
        val ivValue = preferences.getString(KEY_TOKEN_IV, null) ?: return ""
        val encryptedValue = preferences.getString(KEY_TOKEN_CIPHER, null) ?: return ""
        return try {
            val cipher = Cipher.getInstance("AES/GCM/NoPadding")
            val iv = Base64.decode(ivValue, Base64.NO_WRAP)
            val encrypted = Base64.decode(encryptedValue, Base64.NO_WRAP)
            cipher.init(Cipher.DECRYPT_MODE, tokenKey(), GCMParameterSpec(128, iv))
            String(cipher.doFinal(encrypted), StandardCharsets.UTF_8)
        } catch (_: Exception) {
            ""
        }
    }

    private fun tokenKey(): SecretKey {
        val keyStore = KeyStore.getInstance("AndroidKeyStore").apply { load(null) }
        val existing = keyStore.getKey(KEY_ALIAS, null) as? SecretKey
        if (existing != null) return existing
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore")
        generator.init(
            KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setRandomizedEncryptionRequired(true)
                .build()
        )
        return generator.generateKey()
    }

    override fun onInit(status: Int) {
        ttsReady = status == TextToSpeech.SUCCESS
        if (ttsReady) {
            tts?.language = Locale.ENGLISH
            val maleEnglishVoice = tts?.voices
                ?.filter { it.locale.language == "en" }
                ?.firstOrNull { it.name.contains("male", ignoreCase = true) }
            if (maleEnglishVoice != null) {
                tts?.voice = maleEnglishVoice
            }
        }
    }

    override fun onDestroy() {
        tts?.stop()
        tts?.shutdown()
        worker.shutdownNow()
        super.onDestroy()
    }

    private fun rounded(color: Int, radiusDp: Int, stroke: Int? = null): GradientDrawable =
        GradientDrawable().apply {
            setColor(color)
            cornerRadius = dp(radiusDp).toFloat()
            if (stroke != null) setStroke(dp(1), stroke)
        }

    private fun dp(value: Int): Int = (value * resources.displayMetrics.density).toInt()

    companion object {
        private const val REQUEST_AUDIO = 410
        private const val REQUEST_SPEECH = 411
        private const val KEY_MODE = "mode"
        private const val KEY_SERVER = "server"
        private const val KEY_TOKEN_CIPHER = "token_cipher"
        private const val KEY_TOKEN_IV = "token_iv"
        private const val KEY_OFFLINE_QUEUE = "offline_command_queue"
        private const val KEY_ALIAS = "wing_phone_bearer_key"
    }
}
