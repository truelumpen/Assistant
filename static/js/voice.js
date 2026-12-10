// Voice input: record from the mic, show live volume bars, send the clip to Whisper.

import { api, problem } from "./api.js";
import { autoGrow, updateSendButton } from "./composer.js";
import { els } from "./state.js";

const BAR_WIDTH = 3;
const BAR_GAP = 2;
const SAMPLE_MS = 50; // one new bar every 50 ms: the bars scroll left as you speak

let session = null; // the recording in progress, or null

els.mic.onclick = start;
els.recordCancel.onclick = () => stop(false);
els.recordDone.onclick = () => stop(true);

async function start() {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    alert("Microphone access is blocked. Allow it in your browser to use voice input.");
    return;
  }

  // An AnalyserNode reads the live signal so the bars can follow the voice.
  const audio = new AudioContext();
  const analyser = audio.createAnalyser();
  analyser.fftSize = 1024;
  audio.createMediaStreamSource(stream).connect(analyser);

  const recorder = new MediaRecorder(stream);
  const chunks = [];
  recorder.ondataavailable = (e) => chunks.push(e.data);
  recorder.start();

  session = { stream, audio, analyser, recorder, chunks, levels: [], startedAt: Date.now() };
  session.timer = setInterval(sample, SAMPLE_MS);
  showRecorder(true);
}

// Loudness of the last few milliseconds (root mean square), scaled to 0..1.
function sample() {
  const samples = new Float32Array(session.analyser.fftSize);
  session.analyser.getFloatTimeDomainData(samples);
  const rms = Math.sqrt(samples.reduce((sum, x) => sum + x * x, 0) / samples.length);
  session.levels.push(Math.min(1, rms * 4)); // speech rarely goes past 0.25 RMS
  draw();
  const seconds = Math.floor((Date.now() - session.startedAt) / 1000);
  els.recordTime.textContent = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

function draw() {
  const canvas = els.bars;
  const ratio = devicePixelRatio || 1;
  // Match the canvas to its on-screen size so the bars stay sharp on any screen.
  canvas.width = canvas.clientWidth * ratio;
  canvas.height = canvas.clientHeight * ratio;
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);
  ctx.fillStyle = getComputedStyle(canvas).color;

  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  const fits = Math.floor(width / (BAR_WIDTH + BAR_GAP));
  const visible = session.levels.slice(-fits);
  visible.forEach((level, i) => {
    // Newest bar on the right; quiet moments still show a small dot.
    const barHeight = Math.max(2, level * height);
    const x = width - (visible.length - i) * (BAR_WIDTH + BAR_GAP);
    ctx.beginPath();
    ctx.roundRect(x, (height - barHeight) / 2, BAR_WIDTH, barHeight, BAR_WIDTH / 2);
    ctx.fill();
  });
}

async function stop(transcribe) {
  const { stream, audio, recorder, chunks, timer } = session;
  session = null;
  clearInterval(timer);
  const stopped = new Promise((resolve) => (recorder.onstop = resolve));
  recorder.stop();
  await stopped;
  stream.getTracks().forEach((track) => track.stop()); // turns off the mic indicator
  audio.close();
  showRecorder(false);
  if (!transcribe) return;

  els.mic.classList.add("transcribing");
  const form = new FormData();
  form.append("audio", new Blob(chunks, { type: chunks[0]?.type }), "clip");
  let text;
  try {
    ({ text } = await (await api("/api/transcribe", { method: "POST", body: form })).json());
  } catch (err) {
    return alert(problem(err, "Couldn't understand that recording."));
  } finally {
    els.mic.classList.remove("transcribing");  // also after a lost connection: the mic must work again
  }

  // The text goes into the box, not straight to the chat, so it can be checked first.
  els.input.value = [els.input.value.trim(), text].filter(Boolean).join(" ");
  autoGrow();
  updateSendButton();
  els.input.focus();
}

function showRecorder(on) {
  els.inputRow.hidden = on;
  els.recorder.hidden = !on;
  if (!on) els.recordTime.textContent = "0:00";
}
