package com.wing.android

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.provider.ContactsContract
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.Ringtone
import android.media.RingtoneManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.BatteryManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.MediaStore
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
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetAddress
import java.net.URL
import java.nio.charset.StandardCharsets
import java.security.KeyStore
import java.security.MessageDigest
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.Mac
import javax.crypto.SecretKey
import javax.crypto.spec.SecretKeySpec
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
    private val handler = Handler(Looper.getMainLooper())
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
    private var activeRing: Ringtone? = null
    private val inFlightPhoneActions = ConcurrentHashMap.newKeySet<String>()
    private val phoneQueuePollActive = AtomicBoolean(false)

    private val queuePoll = object : Runnable {
        override fun run() {
            pollPhoneQueue()
            handler.postDelayed(this, QUEUE_POLL_MS)
        }
    }

    private fun localPhoneAppTarget(command: String): String? {
        val target = Regex("^(?:open|launch|start)\\s+(.+)$")
            .matchEntire(command.trim())
            ?.groupValues
            ?.getOrNull(1)
            ?.trim()
        return target?.takeIf { resolvePhoneApp(it) != null }
    }

    private fun resolvePhoneApp(target: String): Pair<String, String>? {
        val normalized = target.trim().lowercase(Locale.ROOT).replace(Regex("\\s+"), " ")
        return when (normalized) {
            "whatsapp" -> "com.whatsapp" to "WhatsApp"
            "brave" -> "com.brave.browser" to "Brave"
            "youtube" -> "com.google.android.youtube" to "YouTube"
            "spotify" -> "com.spotify.music" to "Spotify"
            "maps", "google maps" -> "com.google.android.apps.maps" to "Maps"
            "ff", "free fire", "freefire" -> "com.dts.freefireth" to "Free Fire"
            "ff max", "free fire max", "freefire max", "freefiremax" ->
                "com.dts.freefiremax" to "Free Fire MAX"
            else -> null
        }
    }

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
        updateStatus("OFFLINE", false)
        syncModeToServer(mode)
        window.decorView.postDelayed({ requestVoiceInput() }, 900)
    }

    override fun onResume() {
        super.onResume()
        handler.removeCallbacks(queuePoll)
        handler.post(queuePoll)
    }

    override fun onPause() {
        handler.removeCallbacks(queuePoll)
        super.onPause()
    }

    override fun onDestroy() {
        handler.removeCallbacksAndMessages(null)
        activeRing?.stop()
        worker.shutdownNow()
        tts?.shutdown()
        super.onDestroy()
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
        header.addView(brand)
        statusLabel = TextView(this).apply {
            text = "OFFLINE"
            textSize = 9f
            letterSpacing = 0.04f
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            typeface = Typeface.MONOSPACE
            setTextColor(blue)
        }
        header.addView(statusLabel, LinearLayout.LayoutParams(0, dp(36), 1f))
        root.addView(header, LinearLayout.LayoutParams(-1, dp(42)))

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

        val reactor = hudButton("W I N G\nTAP TO SPEAK", cyan).apply {
            textSize = 22f
            letterSpacing = 0.14f
            setOnClickListener { requestVoiceInput() }
        }
        root.addView(reactor, LinearLayout.LayoutParams(-1, dp(120)).apply {
            setMargins(0, dp(8), 0, dp(8))
        })
        root.addView(label("RECENT COMMANDS"), LinearLayout.LayoutParams(-1, dp(24)))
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

        root.addView(label("QUICK ACTIONS"), LinearLayout.LayoutParams(-1, dp(24)))
        val actionRows = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        listOf(
            listOf("WHATSAPP", "Open WhatsApp on phone"),
            listOf("BRAVE", "Open Brave on phone"),
            listOf("YOUTUBE", "Open YouTube on phone"),
            listOf("RING PC / PHONE", "Ring my phone")
        ).chunked(2).forEach { rowActions ->
            val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            rowActions.forEach { action ->
                val button = hudButton(action[0], cyan)
                button.setOnClickListener {
                    if (action[0] == "RING PC / PHONE") showRingChoices()
                    else dispatchCommand(action[1])
                }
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
        val sendButton = hudButton("SEND", cyan).apply {
            setOnClickListener { sendTypedCommand() }
        }
        composer.addView(sendButton, LinearLayout.LayoutParams(dp(68), dp(48)))
        root.addView(composer, LinearLayout.LayoutParams(-1, dp(54)))

        val settingsToggle = TextView(this).apply {
            text = "⚙"
            textSize = 17f
            typeface = Typeface.MONOSPACE
            setTextColor(muted)
            gravity = Gravity.END or Gravity.CENTER_VERTICAL
            setOnClickListener {
                val opening = settingsPanel.visibility != View.VISIBLE
                settingsPanel.visibility = if (opening) View.VISIBLE else View.GONE
            }
        }
        root.addView(settingsToggle, LinearLayout.LayoutParams(-1, dp(30)))
        settingsPanel = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(11), dp(8), dp(11), dp(10))
            background = rounded(panelColor, 14, stroke = Color.rgb(19, 62, 72))
        }
        serverInput = EditText(this).apply {
            hint = "Server URL  (e.g. http://192.168.1.20:8000)"
            setText(preferences.getString(KEY_SERVER, USB_SERVER))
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
        settingsPanel.visibility = View.GONE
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
        val phoneCommand = parsePhoneTargetCommand(command)
        if (phoneCommand != null) {
            executePhoneAction(phoneCommand, acknowledge = false)
            return
        }
        sendToServer(command)
    }

    private fun showRingChoices() {
        AlertDialog.Builder(this)
            .setTitle("Ring")
            .setItems(arrayOf("This phone", "Connected PC")) { _, choice ->
                dispatchCommand(if (choice == 0) "ring my phone" else "ring PC")
            }
            .show()
    }

    private fun parsePhoneTargetCommand(command: String): JSONObject? {
        val text = command.trim()
        if (text.matches(Regex("ring\\s+(?:my\\s+)?phone[.!]?", RegexOption.IGNORE_CASE))) {
            return JSONObject().put("action", "ring_phone").put("target", "phone")
        }
        val open = Regex(
            "(?:open|launch|start)\\s+(.+?)\\s+on\\s+(?:my\\s+)?(?:phone|mobile)[.!]?",
            RegexOption.IGNORE_CASE,
        ).matchEntire(text)
        if (open != null) {
            val target = open.groupValues[1].trim()
            val action = if (target.equals("camera", true)) "open_camera" else "open_app"
            return JSONObject().put("action", action).put("target", target)
        }
        val call = Regex(
            "call\\s+(.+?)\\s+on\\s+(?:my\\s+)?(?:phone|mobile)[.!]?",
            RegexOption.IGNORE_CASE,
        ).matchEntire(text)
        if (call != null) return JSONObject().put("action", "call_contact").put("target", call.groupValues[1].trim())

        val whatsapp = Regex(
            "send\\s+whatsapp\\s+on\\s+(?:my\\s+)?(?:phone|mobile)\\s+to\\s+(.+?)\\s+(?:saying|with message)\\s+(.+)",
            RegexOption.IGNORE_CASE,
        ).matchEntire(text)
        if (whatsapp != null) {
            return JSONObject()
                .put("action", "whatsapp_message")
                .put("target", whatsapp.groupValues[1].trim())
                .put("extra", whatsapp.groupValues[2].trim())
        }
        return null
    }

    private fun pollPhoneQueue() {
        val token = decryptToken()
        if (token.isBlank() || !phoneQueuePollActive.compareAndSet(false, true)) return
        worker.execute {
            var connection: HttpURLConnection? = null
            try {
                val server = findReachableServer() ?: return@execute
                connection = (URL("$server/api/phone/pending").openConnection() as HttpURLConnection).apply {
                    requestMethod = "GET"
                    connectTimeout = 2_500
                    readTimeout = 2_500
                    setRequestProperty("Authorization", "Bearer $token")
                }
                if (connection.responseCode !in 200..299) {
                    throw IllegalStateException("Phone queue returned HTTP ${connection.responseCode}")
                }
                val payload = connection.inputStream.bufferedReader(StandardCharsets.UTF_8).use { it.readText() }
                val response = JSONObject(payload)
                val action = response.optJSONObject("action")
                if (response.optBoolean("has_action") && action != null) {
                    val actionId = action.optString("action_id")
                    if (actionId.isNotBlank() && inFlightPhoneActions.add(actionId)) {
                        runOnUiThread { executePhoneAction(action, acknowledge = true) }
                    }
                } else {
                    runOnUiThread {
                        updateStatus(if (server == USB_SERVER) "USB" else "WI-FI", true)
                    }
                }
            } catch (_: Exception) {
                runOnUiThread { updateStatus("OFFLINE", false) }
            } finally {
                connection?.disconnect()
                phoneQueuePollActive.set(false)
            }
        }
    }

    private fun executePhoneAction(action: JSONObject, acknowledge: Boolean) {
        val name = action.optString("action")
        val target = action.optString("target")
        val extra = action.optString("extra")
        var success = true
        var message = ""
        try {
            when (name) {
                "open_app" -> {
                    val app = resolvePhoneApp(target)
                    if (app == null) {
                        success = false
                        message = "That app is not in the phone's allowed app list."
                    } else {
                        val launch = packageManager.getLaunchIntentForPackage(app.first)
                        if (launch == null) {
                            success = false
                            message = "${app.second} is not installed."
                        } else {
                            startActivity(launch)
                            message = "Opening ${app.second}."
                        }
                    }
                }
                "open_camera" -> {
                    startActivity(Intent(MediaStore.ACTION_IMAGE_CAPTURE))
                    message = "Opening the camera."
                }
                "ring_phone" -> {
                    activeRing?.stop()
                    activeRing = RingtoneManager.getRingtone(
                        this,
                        RingtoneManager.getDefaultUri(RingtoneManager.TYPE_RINGTONE),
                    )
                    activeRing?.play()
                    handler.postDelayed({ activeRing?.stop() }, PHONE_RING_DURATION_MS)
                    message = "Ringing this phone for a few seconds."
                }
                "call_contact" -> {
                    if (target.matches(Regex("\\+?[0-9][0-9\\s().-]*"))) {
                        startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:${Uri.encode(target)}")))
                        message = "Dialer opened. Review the number and confirm the call."
                    } else {
                        val picker = Intent(Intent.ACTION_PICK, ContactsContract.CommonDataKinds.Phone.CONTENT_URI)
                        picker.putExtra(Intent.EXTRA_TITLE, "Select $target to review the call")
                        startActivityForResult(picker, REQUEST_PHONE_CONTACT)
                        message = "Select the matching contact; WING will open the dialer for your confirmation."
                    }
                }
                "whatsapp_message" -> {
                    val query = buildString {
                        if (target.matches(Regex("\\+?[0-9][0-9\\s().-]*"))) {
                            append("phone=").append(target.filter { it.isDigit() })
                            append('&')
                        }
                        append("text=").append(java.net.URLEncoder.encode(extra, "UTF-8"))
                    }
                    startActivity(Intent(Intent.ACTION_VIEW, Uri.parse("https://api.whatsapp.com/send?$query")))
                    message = "WhatsApp opened with a draft. Review and send it yourself."
                }
                else -> {
                    success = false
                    message = "Unsupported phone action: $name"
                }
            }
        } catch (error: Exception) {
            success = false
            message = error.message ?: "Android could not complete that action."
        }
        showReply(message, success)
        val actionId = action.optString("action_id")
        if (acknowledge && actionId.isNotBlank()) {
            reportPhoneAction(actionId, success, message)
        }
    }

    private fun reportPhoneAction(actionId: String, success: Boolean, message: String) {
        val token = decryptToken()
        if (token.isBlank()) return
        worker.execute {
            var connection: HttpURLConnection? = null
            try {
                val server = findReachableServer() ?: return@execute
                connection = (URL("$server/api/phone/result").openConnection() as HttpURLConnection).apply {
                    requestMethod = "POST"
                    connectTimeout = 3_000
                    readTimeout = 3_000
                    doOutput = true
                    setRequestProperty("Content-Type", "application/json; charset=utf-8")
                    setRequestProperty("Authorization", "Bearer $token")
                }
                val body = JSONObject()
                    .put("action_id", actionId)
                    .put("success", success)
                    .put("result", message)
                    .toString()
                    .toByteArray(StandardCharsets.UTF_8)
                connection.outputStream.use { it.write(body) }
                if (connection.responseCode !in 200..299) {
                    throw IllegalStateException("Phone result endpoint returned HTTP ${connection.responseCode}")
                }
                inFlightPhoneActions.remove(actionId)
            } catch (error: Exception) {
                runOnUiThread {
                    addMessage("LINK", error.message ?: "Could not acknowledge the phone command.", muted)
                }
            } finally {
                connection?.disconnect()
            }
        }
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
                    response.optJSONObject("phone_action")?.let {
                        executePhoneAction(it, acknowledge = false)
                    }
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
            if (isServerReachable(server)) return server
        }
        val discovered = discoverServer(decryptToken()) ?: return null
        return discovered.takeIf(::isServerReachable)
    }

    private fun isServerReachable(server: String): Boolean {
        var connection: HttpURLConnection? = null
        return try {
            connection = (URL("$server/health").openConnection() as HttpURLConnection).apply {
                requestMethod = "GET"
                connectTimeout = 1_500
                readTimeout = 1_500
            }
            connection.responseCode in 200..299
        } catch (_: Exception) {
            false
        } finally {
            connection?.disconnect()
        }
    }

    private fun discoverServer(token: String): String? {
        if (token.isBlank()) return null
        return try {
            DatagramSocket().use { socket ->
                socket.broadcast = true
                socket.soTimeout = 450
                val request = PHONE_DISCOVERY_REQUEST.toByteArray(StandardCharsets.US_ASCII)
                socket.send(
                    DatagramPacket(
                        request,
                        request.size,
                        InetAddress.getByName("255.255.255.255"),
                        PHONE_DISCOVERY_PORT,
                    )
                )
                val responseBytes = ByteArray(256)
                val response = DatagramPacket(responseBytes, responseBytes.size)
                socket.receive(response)
                val fields = String(response.data, response.offset, response.length, StandardCharsets.US_ASCII)
                    .split('|', limit = 2)
                if (fields.size != 2) return null
                val server = fields[0]
                val uri = Uri.parse(server)
                val host = uri.host ?: return null
                val address = InetAddress.getByName(host)
                if (uri.scheme != "http" || uri.port != 8000 || !address.isSiteLocalAddress) return null

                val mac = Mac.getInstance("HmacSHA256")
                mac.init(SecretKeySpec(token.toByteArray(StandardCharsets.UTF_8), "HmacSHA256"))
                val expected = mac.doFinal(server.toByteArray(StandardCharsets.UTF_8))
                    .joinToString("") { byte -> "%02x".format(byte.toInt() and 0xff) }
                if (MessageDigest.isEqual(
                        expected.toByteArray(StandardCharsets.US_ASCII),
                        fields[1].toByteArray(StandardCharsets.US_ASCII),
                    )
                ) server else null
            }

        } catch (_: Exception) {
            null
        }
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
            localPhoneAppTarget(normalized) != null -> {
                val app = resolvePhoneApp(localPhoneAppTarget(normalized).orEmpty())
                if (app != null) launchPackage(app.first, app.second)
            }
            normalized.contains("open camera") -> {
                executePhoneAction(JSONObject().put("action", "open_camera"), acknowledge = false)
            }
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
        } else if (requestCode == REQUEST_PHONE_CONTACT && resultCode == RESULT_OK) {
            val contactUri = data?.data
            if (contactUri != null) {
                try {
                    contentResolver.query(
                        contactUri,
                        arrayOf(ContactsContract.CommonDataKinds.Phone.NUMBER),
                        null,
                        null,
                        null,
                    )?.use { cursor ->
                        if (cursor.moveToFirst()) {
                            val number = cursor.getString(0)
                            startActivity(Intent(Intent.ACTION_DIAL, Uri.parse("tel:${Uri.encode(number)}")))
                            showReply("Dialer opened. Review the number and confirm the call.", true)
                        }
                    }
                } catch (error: Exception) {
                    showReply(error.message ?: "Could not read the selected contact.", false)
                }
            }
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
        private const val REQUEST_PHONE_CONTACT = 412
        private const val KEY_MODE = "mode"
        private const val KEY_SERVER = "server"
        private const val KEY_TOKEN_CIPHER = "token_cipher"
        private const val KEY_TOKEN_IV = "token_iv"
        private const val KEY_OFFLINE_QUEUE = "offline_command_queue"
        private const val KEY_ALIAS = "wing_phone_bearer_key"
        private const val PHONE_RING_DURATION_MS = 12_000L
        private const val PHONE_DISCOVERY_PORT = 38454
        private const val PHONE_DISCOVERY_REQUEST = "WING_DISCOVER_V1"
        private const val USB_SERVER = "http://127.0.0.1:8000"
        private const val QUEUE_POLL_MS = 1_500L
    }
}
