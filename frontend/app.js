const state = {
  ws: null,
  wakeWords: ["hey wing", "hay wing", "hey win", "hey ving", "wing"],
  listening: false,
  pttActive: false,
  speaking: false,
  processing: false,
  mediaStream: null,
  recorder: null,
  audioCtx: null,
  analyser: null,
  vadTimer: null,
  hasSpoken: false,
  silenceStart: null,
  utteranceStart: null,
  currentAudio: null,
  audioLevel: 0,
  pendingChallengeId: null,
};

const el = (id) => document.getElementById(id);

function initCoreVisualizer() {
  const canvas = el("core-canvas");
  const ctx = canvas.getContext("2d");
  let angle = 0;

  function render() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const cx = canvas.width / 2;
    const cy = canvas.height / 2;

    if (state.analyser && (state.listening || state.pttActive)) {
      const data = new Uint8Array(state.analyser.frequencyBinCount);
      state.analyser.getByteFrequencyData(data);
      const avg = data.reduce((a, b) => a + b, 0) / data.length;
      state.audioLevel = avg / 70;
    } else if (state.speaking) {
      state.audioLevel = 0.45 + Math.sin(Date.now() / 70) * 0.35;
    } else {
      state.audioLevel *= 0.9;
    }

    const pulse = Math.min(28, state.audioLevel * 24);
    const baseColor = state.processing ? "#2979ff" : (state.pttActive || state.hasSpoken) ? "#00ffa3" : "#00e5ff";
    angle += state.processing ? 0.04 : 0.012;

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(angle);
    ctx.strokeStyle = "rgba(0, 229, 255, 0.35)";
    ctx.lineWidth = 2;
    for (let i = 0; i < 6; i++) {
      ctx.beginPath();
      ctx.arc(0, 0, 74 + pulse * 0.3, (i * Math.PI) / 3, (i * Math.PI) / 3 + 0.65);
      ctx.stroke();
    }
    ctx.restore();

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(-angle * 1.6);
    ctx.strokeStyle = baseColor;
    ctx.lineWidth = 3;
    ctx.setLineDash([18, 10]);
    ctx.beginPath();
    ctx.arc(0, 0, 50 + pulse * 0.5, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();

    const grad = ctx.createRadialGradient(cx, cy, 4, cx, cy, 36 + pulse);
    grad.addColorStop(0, "#ffffff");
    grad.addColorStop(0.35, baseColor);
    grad.addColorStop(1, "rgba(0, 229, 255, 0)");
    ctx.fillStyle = grad;
    ctx.beginPath();
    ctx.arc(cx, cy, 36 + pulse, 0, Math.PI * 2);
    ctx.fill();

    const bars = 28;
    const startX = cx - (bars * 6) / 2;
    for (let i = 0; i < bars; i++) {
      const wave = Math.sin(Date.now() / 110 + i * 0.5) * (6 + pulse * 1.2);
      const h = Math.max(3, Math.abs(wave));
      ctx.fillStyle = "rgba(0, 229, 255, 0.7)";
      ctx.fillRect(startX + i * 6, cy + 88 - h / 2, 3, h);
    }

    requestAnimationFrame(render);
  }
  render();
}

function stopSpeaking() {
  if (state.currentAudio) {
    state.currentAudio.pause();
    state.currentAudio = null;
  }
  state.speaking = false;
}

async function speakMaleNeural(text, overrideLang = null) {
  stopSpeaking();
  if (!text) return;
  const lang = overrideLang || (el("lang-select") ? el("lang-select").value : "english");
  try {
    const res = await fetch("/api/tts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, language: lang }),
    });
    const tts = await res.json();
    if (tts.success && tts.data?.audio_base64) {
      const audio = new Audio(`data:${tts.data.mime_type};base64,${tts.data.audio_base64}`);
      state.currentAudio = audio;
      state.speaking = true;
      audio.onended = () => { state.speaking = false; };
      await audio.play();
    }
  } catch (_) {
    state.speaking = false;
  }
}

function handleRecognizedText(rawText, forceSend = false) {
  const clean = (rawText || "").trim();
  if (!clean) return;
  el("live-transcript").textContent = `HEARD: "${clean}"`;

  const lower = clean.toLowerCase();
  const wakeHit = state.wakeWords.find((w) => lower.includes(w));
  if (wakeHit) {
    const stripped = clean.replace(new RegExp(wakeHit, "i"), "").replace(/^[,.\s]+/, "").trim();
    sendCommand(stripped || "At your service, Sir.");
  } else if (forceSend || el("continuous-toggle").checked) {
    sendCommand(clean);
  }
}

async function sendAudioBlobToWhisper(blob, forceSend = false) {
  el("live-transcript").textContent = "DECODING WITH WHISPER LARGE-V3 + PHONETIC FILTER...";
  const form = new FormData();
  form.append("audio", blob, "speech.webm"); form.append("language", el("lang-select") ? el("lang-select").value : "auto");
  try {
    const res = await fetch("/api/stt", { method: "POST", body: form });
    const data = await res.json();
    if (data.success && data.data?.text) {
      handleRecognizedText(data.data.text, forceSend);
    } else {
      el("live-transcript").textContent = data.message || "No clear speech detected. Hold Spacebar and speak clearly.";
    }
  } catch (_) {
    el("live-transcript").textContent = "Transcription fault.";
  }
}

// --- HIGH-BITRATE PUSH-TO-TALK WITH 350MS TAIL BUFFER ---
let pttStream = null;
let pttRecorder = null;
let pttChunks = [];
let pttPeakRms = 0;
let pttMeterTimer = null;

async function startPushToTalk() {
  if (state.pttActive || state.processing) return;
  stopSpeaking();
  state.pttActive = true;
  pttPeakRms = 0;
  el("ptt-btn").textContent = "RECORDING... RELEASE WHEN DONE";
  el("ptt-btn").classList.add("listening");
  el("mic-status").innerHTML = 'MIC: <strong class="cyan">HD RECORDING</strong>';
  el("live-transcript").textContent = "Listening... speak clearly, release when done.";

  try {
    // noiseSuppression: false prevents Windows Realtek mics from chopping off the first syllable
    pttStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: true, channelCount: 1 },
    });
    state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
    const src = state.audioCtx.createMediaStreamSource(pttStream);
    state.analyser = state.audioCtx.createAnalyser();
    state.analyser.fftSize = 256;
    src.connect(state.analyser);

    const timeData = new Uint8Array(state.analyser.fftSize);
    pttMeterTimer = setInterval(() => {
      if (!state.analyser) return;
      state.analyser.getByteTimeDomainData(timeData);
      let sum = 0;
      for (let i = 0; i < timeData.length; i++) {
        const v = (timeData[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / timeData.length);
      if (rms > pttPeakRms) pttPeakRms = rms;
    }, 60);

    pttChunks = [];
    const mimeType = "audio/webm";
    pttRecorder = new MediaRecorder(pttStream, { mimeType, audioBitsPerSecond: 128000 });
    pttRecorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) pttChunks.push(e.data); };
    pttRecorder.onstop = async () => {
      clearInterval(pttMeterTimer);
      pttStream?.getTracks().forEach((t) => t.stop());
      pttStream = null;
      if (pttPeakRms < 0.004) {
        el("live-transcript").textContent = "Mic volume too low Ã¢â‚¬â€ check your Windows microphone input or speak closer.";
        return;
      }
      if (pttChunks.length > 0) {
        const blob = new Blob(pttChunks, { type: mimeType });
        await sendAudioBlobToWhisper(blob, true);
      }
    };
    pttRecorder.start(100);
  } catch (err) {
    state.pttActive = false;
    el("ptt-btn").textContent = "HOLD TO SPEAK";
    el("ptt-btn").classList.remove("listening");
    el("live-transcript").textContent = `Mic error: ${err.message}`;
  }
}

function stopPushToTalk() {
  if (!state.pttActive) return;
  state.pttActive = false;
  el("ptt-btn").textContent = "HOLD TO SPEAK";
  el("ptt-btn").classList.remove("listening");
  el("mic-status").innerHTML = state.listening ? 'MIC: <strong class="cyan">AUTO</strong>' : 'MIC: <strong class="muted">STANDBY</strong>';
  // Keep recording 350ms after button release so the final word is never cut off
  setTimeout(() => {
    if (pttRecorder && pttRecorder.state === "recording") {
      pttRecorder.stop();
    }
  }, 350);
}

const pttBtn = el("ptt-btn");
pttBtn.addEventListener("mousedown", startPushToTalk);
window.addEventListener("mouseup", stopPushToTalk);
pttBtn.addEventListener("touchstart", (e) => { e.preventDefault(); startPushToTalk(); });
pttBtn.addEventListener("touchend", (e) => { e.preventDefault(); stopPushToTalk(); });

window.addEventListener("keydown", (e) => {
  if (e.code === "Space" && document.activeElement !== el("chat-input") && !e.repeat) {
    e.preventDefault();
    startPushToTalk();
  }
});
window.addEventListener("keyup", (e) => {
  if (e.code === "Space" && state.pttActive) {
    e.preventDefault();
    stopPushToTalk();
  }
});

// --- HANDS-FREE AUTO MIC ---
function startUtteranceCycle() {
  if (!state.listening || !state.mediaStream) return;
  const chunks = [];
  state.hasSpoken = false;
  state.silenceStart = null;
  state.utteranceStart = Date.now();

  const mimeType = "audio/webm";
  const recorder = new MediaRecorder(state.mediaStream, { mimeType, audioBitsPerSecond: 128000 });
  state.recorder = recorder;

  recorder.ondataavailable = (e) => { if (e.data && e.data.size > 0) chunks.push(e.data); };
  recorder.onstop = async () => {
    const spoke = state.hasSpoken;
    state.hasSpoken = false;
    if (spoke && chunks.length > 0) {
      const blob = new Blob(chunks, { type: mimeType });
      await sendAudioBlobToWhisper(blob, false);
    }
    if (state.listening) startUtteranceCycle();
  };
  recorder.start(100);
}

async function activateAutoVoice() {
  state.mediaStream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: false, autoGainControl: true, channelCount: 1 },
  });
  state.audioCtx = new (window.AudioContext || window.webkitAudioContext)();
  const src = state.audioCtx.createMediaStreamSource(state.mediaStream);
  state.analyser = state.audioCtx.createAnalyser();
  state.analyser.fftSize = 256;
  src.connect(state.analyser);

  const timeData = new Uint8Array(state.analyser.fftSize);
  state.vadTimer = setInterval(() => {
    if (!state.listening || !state.analyser || state.pttActive) return;
    state.analyser.getByteTimeDomainData(timeData);
    let sum = 0;
    for (let i = 0; i < timeData.length; i++) {
      const v = (timeData[i] - 128) / 128;
      sum += v * v;
    }
    const rms = Math.sqrt(sum / timeData.length);
    if (rms > 0.04 && state.speaking) stopSpeaking();
    if (state.processing) return;

    if (rms > 0.012) {
      if (!state.hasSpoken) {
        state.hasSpoken = true;
        el("live-transcript").textContent = "VOICE DETECTED Ã¢â‚¬â€ LISTENING...";
      }
      state.silenceStart = null;
    } else if (state.hasSpoken) {
      if (!state.silenceStart) state.silenceStart = Date.now();
      else if (Date.now() - state.silenceStart > 1600) {
        if (state.recorder && state.recorder.state === "recording") state.recorder.stop();
      }
    } else if (Date.now() - state.utteranceStart > 5500) {
      if (state.recorder && state.recorder.state === "recording") state.recorder.stop();
    }
  }, 100);

  startUtteranceCycle();
}

function deactivateAutoVoice() {
  clearInterval(state.vadTimer);
  state.vadTimer = null;
  if (state.recorder && state.recorder.state === "recording") {
    state.hasSpoken = false;
    state.recorder.stop();
  }
  state.mediaStream?.getTracks().forEach((t) => t.stop());
  state.mediaStream = null;
}

el("mic-toggle").addEventListener("click", async () => {
  if (state.listening) deactivateAutoVoice();
  await setAutoVoiceEnabled(!state.listening);
});

async function setAutoVoiceEnabled(enabled) {
  const btn = el("mic-toggle");
  const status = el("mic-status");
  if (!enabled) {
    state.listening = false;
    deactivateAutoVoice();
    btn.textContent = "AUTO MIC: OFF";
    status.innerHTML = 'MIC: <strong class="muted">STANDBY</strong>';
    return;
  }
  try {
    state.listening = true;
    await activateAutoVoice();
    btn.textContent = "AUTO MIC: ON";
    status.innerHTML = 'MIC: <strong class="cyan">AUTO</strong>';
    el("live-transcript").textContent = "Auto mic active (or hold Spacebar for 100% precision)...";
  } catch (err) {
    state.listening = false;
    btn.textContent = "AUTO MIC: OFF";
    status.innerHTML = 'MIC: <strong class="muted">STANDBY</strong>';
    el("live-transcript").textContent = `Mic error: ${err.message}`;
  }
}

el("interrupt-btn").addEventListener("click", stopSpeaking);

el("mode-select").addEventListener("change", async (e) => {
  await fetch("/api/mode", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mode: e.target.value }),
  });
});

el("lang-select").addEventListener("change", async (e) => {
  await fetch("/api/language", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ language: e.target.value }),
  });
});

function appendMessage(role, text, tools = [], brain = "") {
  const stream = el("chat-stream");
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  const brainTag = brain ? ` [${brain}]` : "";
  const toolTag = tools.length ? ` // TOOLS: ${tools.join(", ")}` : "";
  div.innerHTML = `<div class="meta">${role === "user" ? "SIR" : "WING"}${brainTag}${toolTag}</div><div></div>`;
  div.lastChild.textContent = text;
  stream.appendChild(div);
  stream.scrollTop = stream.scrollHeight;
}

async function sendCommand(text) {
  if (!text.trim() || state.processing) return;
  appendMessage("user", text);
  state.processing = true;
  el("ai-status").innerHTML = 'BRAIN: <strong class="cyan">COMPUTING...</strong>';

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    const data = await res.json();
    el("ai-status").innerHTML = `BRAIN: <strong class="cyan">${data.brain || "ONLINE"}</strong>`;
    if (data.language && el("lang-select")) el("lang-select").value = data.language;
    appendMessage("ai", data.reply, data.tools_used || [], data.brain || "");
    speakMaleNeural(data.reply, data.turn_language || data.language);
  } catch (err) {
    appendMessage("ai", `Communication fault: ${err.message}`);
    el("ai-status").innerHTML = 'BRAIN: <strong class="cyan">STANDBY</strong>';
  } finally {
    state.processing = false;
  }
}

el("chat-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const input = el("chat-input");
  const val = input.value;
  input.value = "";
  sendCommand(val);
});

document.querySelectorAll("[data-prompt]").forEach((btn) => {
  btn.addEventListener("click", () => sendCommand(btn.dataset.prompt));
});

el("doc-upload").addEventListener("change", async (e) => {
  const file = e.target.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("file", file);
  const res = await fetch("/api/files/upload", { method: "POST", body: form });
  const data = await res.json();
  appendMessage("ai", data.result.message);
  renderDocs(data.documents);
  e.target.value = "";
});

function updateTelemetry(t) {
  el("cpu-val").textContent = `${t.cpu_percent}%`;
  el("cpu-bar").style.width = `${t.cpu_percent}%`;
  el("ram-val").textContent = `${t.ram_used_gb}/${t.ram_total_gb} GB`;
  el("ram-bar").style.width = `${t.ram_percent}%`;
  el("disk-val").textContent = `${t.disk_percent}%`;
  el("disk-bar").style.width = `${t.disk_percent}%`;
  el("batt-val").textContent = t.battery.percent !== null ? `${t.battery.percent}%` : "AC";
  el("temp-val").textContent = t.temperature_c !== null ? `${t.temperature_c}Ã‚Â°C` : "N/A";
  el("net-status").innerHTML = `NET: <strong class="cyan">Ã¢â€ â€œ${t.net_down_kbps} Ã¢â€ â€˜${t.net_up_kbps} KB/s</strong>`;
  el("uptime-status").innerHTML = `UPTIME: <strong>${t.uptime}</strong>`;
  el("proc-list").innerHTML = (t.top_processes || []).map((p) => `<li><span>${p.name}</span><span>${p.cpu}% CPU</span></li>`).join("");
}

function renderTasks(tasks) {
  el("task-list").innerHTML = tasks.map((t) => `<li class="${t.completed ? "done" : ""}"><span>${t.title}</span>${t.completed ? "" : `<button class="hud-btn small" onclick="completeTask(${t.id})">DONE</button>`}</li>`).join("") || "<li>No active tasks.</li>";
}

window.completeTask = async (id) => {
  const res = await fetch(`/api/tasks/${id}/complete`, { method: "POST" });
  const data = await res.json();
  renderTasks(data.tasks);
};

function renderDocs(docs) {
  el("doc-list").innerHTML = docs.map((d) => `<li><span>${d.filename}</span><span>${d.size_kb} KB</span></li>`).join("") || "<li>No documents indexed.</li>";
}

function renderMemories(memories) {
  el("mem-list").innerHTML = memories.map((m) => `<li><span><strong>${m.key}:</strong> ${m.value}</span><button class="hud-btn danger small" onclick="delMem('${m.key}')">X</button></li>`).join("") || "<li>Memory vault empty.</li>";
}

window.delMem = async (key) => {
  const res = await fetch(`/api/memory/${encodeURIComponent(key)}`, { method: "DELETE" });
  const data = await res.json();
  renderMemories(data.memories);
};

function renderLogs(logs) {
  el("audit-list").innerHTML = logs.map((l) => `<li>[${l.timestamp}] <strong>${l.action}</strong> (${l.status}) - ${l.detail}</li>`).join("");
}

function showSecurityModal(challenge) {
  state.pendingChallengeId = challenge.request_id;
  el("modal-action").textContent = challenge.action.toUpperCase();
  el("modal-desc").textContent = challenge.description;
  el("modal-params").textContent = JSON.stringify(challenge.parameters, null, 2);
  el("security-modal").classList.remove("hidden");
}

function resolveSecurity(approved) {
  if (!state.pendingChallengeId || !state.ws) return;
  state.ws.send(JSON.stringify({ type: "SECURITY_DECISION", payload: { request_id: state.pendingChallengeId, approved } }));
  state.pendingChallengeId = null;
  el("security-modal").classList.add("hidden");
}

el("approve-btn").addEventListener("click", () => resolveSecurity(true));
el("deny-btn").addEventListener("click", () => resolveSecurity(false));

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab, .tab-pane").forEach((n) => n.classList.remove("active"));
    tab.classList.add("active");
    el(`tab-${tab.dataset.tab}`).classList.add("active");
  });
});

function connectWebSocket() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  state.ws = ws;

  ws.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === "TELEMETRY_UPDATE") updateTelemetry(msg.payload);
    if (msg.type === "SECURITY_PROMPT") showSecurityModal(msg.payload);
    if (msg.type === "SECURITY_EXPIRED") el("security-modal").classList.add("hidden");
    if (msg.type === "TIMER_ALERT") {
      appendMessage("ai", msg.payload.message);
      speakMaleNeural(msg.payload.message);
    }
    if (msg.type === "ACTIVITY_LOG") {
      if (msg.payload.logs) renderLogs(msg.payload.logs);
      if (msg.payload.tasks) renderTasks(msg.payload.tasks);
      if (msg.payload.memories) renderMemories(msg.payload.memories);
    }
  };
  ws.onclose = () => setTimeout(connectWebSocket, 2500);
}

async function bootstrap() {
  initCoreVisualizer();
  connectWebSocket();
  const res = await fetch("/api/bootstrap");
  const data = await res.json();
  el("mode-select").value = data.ai_mode || "auto";
  if (el("lang-select")) el("lang-select").value = data.language || "english";

  updateTelemetry(data.telemetry);
  renderTasks(data.tasks);
  renderDocs(data.documents);
  renderMemories(data.memories);
  renderLogs(data.logs);
  appendMessage("ai", "All systems online and calibrated, Sir. At your service.");
  setAutoVoiceEnabled(true);
  monitorSourceChanges();
}

async function monitorSourceChanges() {
  let version = null;
  const check = async () => {
    try {
      const response = await fetch("/api/version", { cache: "no-store" });
      if (!response.ok) return;
      const current = (await response.json()).version;
      if (version && current !== version) {
        window.location.reload();
        return;
      }
      version = current;
    } catch (_) {
      // The next poll retries while the local backend is restarting.
    }
  };
  await check();
  setInterval(check, 1500);
}

bootstrap();
