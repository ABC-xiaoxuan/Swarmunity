import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Icon } from "./Icons";
import { api, appUrl, getBrandAssets } from "../api";
import { tr as trStatic, useI18n } from "../i18n";

// 44-byte valid silent WAV for reliable iOS Safari / Mobile Chrome audio autoplay unlock
const SILENT_WAV_DATA_URI =
  "data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA";

const INCOMPLETE_TAIL_RE =
  /(?:就是说?|然后|那个|但是|不过|因为|所以|而且|或者|比如|比如说|如果|虽然|我觉得|我想|我想想|嗯+|呃+|啊+|哦+|等等|等一下|首先|其次|还有|以及|另外|对了|其实|怎么说|好像|应该|可能|就是|[，、,:：])$/;

const COMPLETE_TAIL_RE =
  /(?:[。！？?!]|吗|呢|没|没有|了吧|行不行|怎么样|好不好|对不对|算了|就这样|拜拜|可以|好的|行吧|谢谢)$/;

const SPEED_OPTIONS = [
  { zh: "0.96x", en: "0.96x", rate: "-4%" },
  { zh: "1.0x", en: "1.0x", rate: "+0%" },
  { zh: "1.02x 推荐", en: "1.02x Rec.", rate: "+2%" },
  { zh: "1.08x", en: "1.08x", rate: "+8%" },
  { zh: "1.15x", en: "1.15x", rate: "+15%" },
];

function computeSilenceDelayMs(rawText) {
  const s = String(rawText || "").trim();
  if (!s) return 1200;
  if (INCOMPLETE_TAIL_RE.test(s)) return 2150;
  if (COMPLETE_TAIL_RE.test(s) && s.length >= 3) return 750;
  if (s.length < 6) return 1450;
  return 950;
}

function getSpeechRecognitionCtor() {
  if (typeof window === "undefined") return null;
  return window.SpeechRecognition || window.webkitSpeechRecognition || null;
}

/**
 * Downsample Float32 PCM chunks from AudioContext sampleRate (44.1/48kHz) to 16kHz mono 16-bit WAV.
 * 100% browser-native, ~32 KB/s, supported identically by agy `read_file` and every Whisper API
 * (avoids Android MediaRecorder `.webm` incompatibility and Google Speech Service blocks).
 */
function encodeChunksToWav16k(chunks, inputSampleRate) {
  let totalLen = 0;
  for (const c of chunks) totalLen += c.length;
  if (totalLen === 0) return null;

  const merged = new Float32Array(totalLen);
  let offset = 0;
  for (const c of chunks) {
    merged.set(c, offset);
    offset += c.length;
  }

  const targetRate = 16000;
  let samples = merged;
  if (inputSampleRate && inputSampleRate > targetRate + 500) {
    const ratio = inputSampleRate / targetRate;
    const newLen = Math.max(1, Math.floor(merged.length / ratio));
    const down = new Float32Array(newLen);
    for (let i = 0; i < newLen; i++) {
      const start = Math.floor(i * ratio);
      const end = Math.min(merged.length, Math.floor((i + 1) * ratio));
      let acc = 0;
      const cnt = Math.max(1, end - start);
      for (let j = start; j < end; j++) acc += merged[j];
      down[i] = acc / cnt;
    }
    samples = down;
  }

  const numSamples = samples.length;
  const buf = new ArrayBuffer(44 + numSamples * 2);
  const view = new DataView(buf);
  const writeStr = (pos, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(pos + i, str.charCodeAt(i));
  };
  writeStr(0, "RIFF");
  view.setUint32(4, 36 + numSamples * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true); // PCM header size
  view.setUint16(20, 1, true); // PCM format
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeStr(36, "data");
  view.setUint32(40, numSamples * 2, true);

  let pos = 44;
  for (let i = 0; i < numSamples; i++) {
    const s = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(pos, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    pos += 2;
  }
  return new Blob([buf], { type: "audio/wav" });
}

/**
 * Incrementally extract complete natural spoken sentences from streaming assistant text.
 */
function extractSpeakableChunks(fullText, consumed, isFinal) {
  const src = String(fullText || "");
  if (consumed >= src.length) return { chunks: [], nextConsumed: consumed };

  let pos = consumed;
  const chunks = [];

  while (pos < src.length) {
    const rest = src.slice(pos);
    const fenceIdx = rest.indexOf("```");
    if (fenceIdx === 0) {
      const endFence = rest.indexOf("```", 3);
      if (endFence === -1) {
        if (!isFinal) break;
        pos = src.length;
        chunks.push(trStatic("具体代码我发在屏幕上了。", "I've put the code on screen for you."));
        break;
      }
      pos += endFence + 3;
      chunks.push(trStatic("具体代码我发在屏幕上了。", "I've put the code on screen for you."));
      continue;
    }

    let splitAt = -1;
    for (let i = 0; i < rest.length; i++) {
      const ch = rest[i];
      if (ch === "\n" || ch === "。" || ch === "！" || ch === "？" || ch === "!" || ch === "?") {
        if ((ch === "!" || ch === "?") && i + 1 < rest.length && (rest[i + 1] === "!" || rest[i + 1] === "?")) {
          continue;
        }
        const cand = rest.slice(0, i + 1).trim();
        const visibleLen = cand.replace(/[\s\p{P}\p{S}]/gu, "").length;
        // Keep short 1-2 sentence replies cohesive (don't chop into stiff micro-fragments!)
        if (visibleLen >= 16 || isFinal) {
          splitAt = i + 1;
          break;
        }
      }
      if (i >= 56 && (ch === "，" || ch === "," || ch === "；" || ch === ";")) {
        splitAt = i + 1;
        break;
      }
    }

    if (splitAt > 0) {
      const seg = rest.slice(0, splitAt).trim();
      pos += splitAt;
      if (seg.replace(/[\s\p{P}\p{S}]/gu, "").length >= 1) {
        chunks.push(seg);
      }
      continue;
    }

    if (isFinal) {
      const tail = rest.trim();
      pos = src.length;
      if (tail.replace(/[\s\p{P}\p{S}]/gu, "").length >= 1) {
        chunks.push(tail);
      }
    }
    break;
  }

  return { chunks, nextConsumed: pos };
}

export function VoiceCallOverlay({
  open,
  onClose,
  undercover = false,
  availableModels = [],
  onApplyChatState,
  onRefreshAfterCall,
  toast,
}) {
  const { tr } = useI18n();
  const brand = getBrandAssets(undercover);
  const srSupported = useMemo(() => Boolean(getSpeechRecognitionCtor()), []);

  const [voiceCfg, setVoiceCfg] = useState({
    tts_provider: "edge",
    voice: "zh-TW-HsiaoYuNeural",
    rate: "+2%",
    pitch: "+0Hz",
    voice_model: "",
    effective_voice_model: "",
    input_mode: "tap",
    beep_enabled: true,
    stt_provider: "browser",
    has_stt_key: false,
    has_tts_key: false,
    stt_api_url: "",
    stt_model: "whisper-large-v3-turbo",
    tts_api_url: "",
    tts_api_model: "tts-1",
    tts_api_voice: "alloy",
    voices: [],
  });
  const [showSettings, setShowSettings] = useState(false);
  const [showAdvancedApi, setShowAdvancedApi] = useState(false);
  const [previewingVoice, setPreviewingVoice] = useState("");
  const [advDraft, setAdvDraft] = useState({
    stt_api_url: "",
    stt_api_key: "",
    stt_model: "whisper-large-v3-turbo",
    tts_provider: "edge",
    tts_api_url: "",
    tts_api_key: "",
    tts_api_model: "tts-1",
    tts_api_voice: "alloy",
  });

  // 3 modes:
  // - "tap"       : Car Blind-Tap (100% pure WebAudio WAV, zero Google dependency, road-noise proof!)
  // - "handsfree" : Adaptive Noise-Floor VAD (100% pure WebAudio WAV, auto-starts & auto-sends on pause!)
  // - "sr"        : Browser Live SpeechRecognition (0ms interim text, requires Safari/Google Speech service)
  const [phase, setPhase] = useState("idle"); // "idle" | "listening" | "thinking" | "speaking"
  const [muted, setMuted] = useState(false);
  const [inputMode, setInputMode] = useState("tap");
  const [liveTranscript, setLiveTranscript] = useState("");
  const [lastUserLine, setLastUserLine] = useState("");
  const [aiCaption, setAiCaption] = useState("");
  const [micLevel, setMicLevel] = useState(0);
  const [vadSpeaking, setVadSpeaking] = useState(false);
  const [waitHint, setWaitHint] = useState("");
  const [errorNote, setErrorNote] = useState("");
  const [undercoverConfirmed, setUndercoverConfirmed] = useState(false);

  // Isolated live voice-turn state from /api/voice/state (never litters main chat timeline!)
  const [voiceRunning, setVoiceRunning] = useState(false);
  const [voiceStatusDetail, setVoiceStatusDetail] = useState("");
  const [voiceStreaming, setVoiceStreaming] = useState(null);
  const [voiceLastReply, setVoiceLastReply] = useState(null);
  const [voiceTurnsCount, setVoiceTurnsCount] = useState(0);

  const openRef = useRef(open);
  const phaseRef = useRef(phase);
  const mutedRef = useRef(muted);
  const inputModeRef = useRef(inputMode);
  const voiceCfgRef = useRef(voiceCfg);
  const voiceRunningRef = useRef(voiceRunning);
  const voiceTurnsCountRef = useRef(voiceTurnsCount);
  const activeTurnSeqRef = useRef(0);

  // Persistent single AudioContext + HTMLAudioElement + WebAudio PCM capture graph
  const audioCtxRef = useRef(null);
  const audioElRef = useRef(null);
  const previewBlobUrlRef = useRef(null);
  const currentAudioNodeRef = useRef(null);
  const wakeLockRef = useRef(null);
  const micStreamRef = useRef(null);
  const micSourceRef = useRef(null);
  const micProcRef = useRef(null);
  const micMuteGainRef = useRef(null);

  // PCM recording & adaptive car noise-floor VAD state (all synchronous inside audio callback!)
  const captureModeRef = useRef("off"); // "off" | "tap" | "vad"
  const pcmChunksRef = useRef([]);
  const preRollRef = useRef([]); // ~400ms ring buffer so first syllable is never clipped in VAD mode
  const vadStateRef = useRef({
    noiseFloor: 0.014,
    calibFrames: 0,
    speechActive: false,
    speechStartMs: 0,
    lastSpeechMs: 0,
    aboveCount: 0,
  });
  const tapStartMsRef = useRef(0);

  // Optional Browser SpeechRecognition refs (ONLY used in "sr" mode, NEVER overlapping with getUserMedia!)
  const srRef = useRef(null);
  const silenceTimerRef = useRef(null);
  const finalBufRef = useRef("");
  const interimBufRef = useRef("");
  const lastSentUtteranceRef = useRef("");
  const lastSentAtRef = useRef(0);

  // Streaming TTS playback pipeline
  const activeTurnRef = useRef(false);
  const baselineMsgCountRef = useRef(0);
  const consumedCharsRef = useRef(0);
  const spokenCountRef = useRef(0);
  const ttsQueueRef = useRef([]);
  const ttsPlayingRef = useRef(false);
  const ttsGenRef = useRef(0);
  const ttsAbortListRef = useRef([]);

  const submitWavBlobRef = useRef(null);
  const startListeningRef = useRef(null);

  useEffect(() => {
    openRef.current = open;
  }, [open]);
  useEffect(() => {
    phaseRef.current = phase;
  }, [phase]);
  useEffect(() => {
    mutedRef.current = muted;
  }, [muted]);
  useEffect(() => {
    inputModeRef.current = inputMode;
  }, [inputMode]);
  useEffect(() => {
    voiceCfgRef.current = voiceCfg;
  }, [voiceCfg]);
  useEffect(() => {
    voiceRunningRef.current = voiceRunning;
  }, [voiceRunning]);
  useEffect(() => {
    voiceTurnsCountRef.current = voiceTurnsCount;
  }, [voiceTurnsCount]);

  const applyVoiceState = useCallback((st) => {
    if (!st) return;
    setVoiceRunning(Boolean(st.running));
    voiceRunningRef.current = Boolean(st.running);
    setVoiceStatusDetail(st.status_detail || "");
    setVoiceStreaming(st.streaming_message || null);
    if (st.last_reply) setVoiceLastReply(st.last_reply);
    if (typeof st.turns_count === "number") {
      setVoiceTurnsCount(st.turns_count);
      voiceTurnsCountRef.current = st.turns_count;
    }
    if (typeof st.turn_seq === "number" && st.turn_seq > activeTurnSeqRef.current) {
      activeTurnSeqRef.current = st.turn_seq;
    }
  }, []);

  // Poll /api/voice/state at 200ms ONLY while a voice turn is actively generating
  useEffect(() => {
    if (!open || !voiceRunning) return;
    let alive = true;
    const timer = setInterval(async () => {
      try {
        const st = await api("/api/voice/state");
        if (alive) applyVoiceState(st);
      } catch (_) {}
    }, 200);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [open, voiceRunning, applyVoiceState]);

  const playCue = useCallback(
    (kind) => {
      if (!voiceCfgRef.current?.beep_enabled) return;
      if (undercover && !undercoverConfirmed) return;
      try {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return;
        if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
          audioCtxRef.current = new AC();
        }
        const ctx = audioCtxRef.current;
        if (ctx.state === "suspended") ctx.resume().catch(() => {});
        const now = ctx.currentTime;
        const osc = ctx.createOscillator();
        const gain = ctx.createGain();
        osc.type = "sine";
        if (kind === "start") {
          osc.frequency.setValueAtTime(520, now);
          osc.frequency.exponentialRampToValueAtTime(680, now + 0.06);
          gain.gain.setValueAtTime(0.001, now);
          gain.gain.linearRampToValueAtTime(0.075, now + 0.012);
          gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.075);
        } else if (kind === "sent") {
          osc.frequency.setValueAtTime(440, now);
          osc.frequency.exponentialRampToValueAtTime(560, now + 0.055);
          gain.gain.setValueAtTime(0.001, now);
          gain.gain.linearRampToValueAtTime(0.065, now + 0.01);
          gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.07);
        } else {
          osc.frequency.setValueAtTime(320, now);
          gain.gain.setValueAtTime(0.001, now);
          gain.gain.linearRampToValueAtTime(0.05, now + 0.01);
          gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.05);
        }
        osc.connect(gain);
        gain.connect(ctx.destination);
        osc.start(now);
        osc.stop(now + 0.09);
      } catch (_) {}
    },
    [undercover, undercoverConfirmed]
  );

  const unlockAudio = useCallback(() => {
    try {
      const AC = window.AudioContext || window.webkitAudioContext;
      if (AC) {
        if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
          audioCtxRef.current = new AC();
        }
        if (audioCtxRef.current.state === "suspended") {
          audioCtxRef.current.resume().catch(() => {});
        }
      }
      if (!audioElRef.current) {
        const a = new Audio();
        a.preload = "auto";
        a.playsInline = true;
        audioElRef.current = a;
      }
      const a = audioElRef.current;
      if (a.paused && !a.src) {
        a.src = SILENT_WAV_DATA_URI;
        a.play().catch(() => {});
      }
    } catch (_) {}
  }, []);

  const clearSilenceTimer = useCallback(() => {
    if (silenceTimerRef.current) {
      clearTimeout(silenceTimerRef.current);
      silenceTimerRef.current = null;
    }
  }, []);

  const stopSpeechRecognition = useCallback(() => {
    clearSilenceTimer();
    const sr = srRef.current;
    srRef.current = null;
    if (sr) {
      try {
        sr.onresult = null;
        sr.onend = null;
        sr.onerror = null;
        sr.stop();
      } catch (_) {}
    }
  }, [clearSilenceTimer]);

  const pausePcmCapture = useCallback(() => {
    captureModeRef.current = "off";
    pcmChunksRef.current = [];
    preRollRef.current = [];
    vadStateRef.current.speechActive = false;
    vadStateRef.current.aboveCount = 0;
    setVadSpeaking(false);
    setMicLevel(0);
  }, []);

  const teardownMicGraph = useCallback(() => {
    pausePcmCapture();
    try {
      if (micProcRef.current) {
        micProcRef.current.onaudioprocess = null;
        micProcRef.current.disconnect();
      }
    } catch (_) {}
    try {
      if (micSourceRef.current) micSourceRef.current.disconnect();
    } catch (_) {}
    try {
      if (micMuteGainRef.current) micMuteGainRef.current.disconnect();
    } catch (_) {}
    micProcRef.current = null;
    micSourceRef.current = null;
    micMuteGainRef.current = null;
    if (micStreamRef.current) {
      try {
        micStreamRef.current.getTracks().forEach((t) => t.stop());
      } catch (_) {}
      micStreamRef.current = null;
    }
  }, [pausePcmCapture]);

  const stopTtsPlayback = useCallback(() => {
    ttsGenRef.current += 1;
    ttsPlayingRef.current = false;
    for (const ctrl of ttsAbortListRef.current) {
      try {
        ctrl.abort();
      } catch (_) {}
    }
    ttsAbortListRef.current = [];
    for (const item of ttsQueueRef.current) {
      if (item.blobUrl) {
        try {
          URL.revokeObjectURL(item.blobUrl);
        } catch (_) {}
      }
    }
    ttsQueueRef.current = [];
    const node = currentAudioNodeRef.current;
    currentAudioNodeRef.current = null;
    if (node) {
      try {
        node.onended = null;
        node.stop();
        node.disconnect();
      } catch (_) {}
    }
    const a = audioElRef.current;
    if (a) {
      try {
        a.onended = null;
        a.onerror = null;
        a.pause();
      } catch (_) {}
    }
  }, []);

  // Open ONE clean WebAudio mic capture graph (works on 100% of Huawei/HarmonyOS/Android/iOS browsers!)
  const ensureMicGraph = useCallback(async () => {
    // Never fight with SpeechRecognition over the phone mic
    stopSpeechRecognition();

    if (micStreamRef.current && micStreamRef.current.active && micProcRef.current) {
      if (audioCtxRef.current && audioCtxRef.current.state === "suspended") {
        await audioCtxRef.current.resume().catch(() => {});
      }
      return true;
    }

    if (!window.isSecureContext) {
      throw new Error(trStatic("当前不是 HTTPS 安全连接，浏览器禁止访问麦克风", "HTTPS is required — the browser blocks microphone access on insecure connections"));
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error(trStatic("当前浏览器不支持 getUserMedia 麦克风接口", "This browser does not support the getUserMedia microphone API"));
    }

    let stream = null;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
        },
      });
    } catch (firstErr) {
      // Some older mobile WebViews reject detailed constraints; retry with plain `{ audio: true }`
      if (firstErr?.name === "OverconstrainedError" || firstErr?.name === "TypeError") {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      } else {
        throw firstErr;
      }
    }

    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) {
      stream.getTracks().forEach((t) => t.stop());
      throw new Error(trStatic("当前浏览器不支持 AudioContext", "This browser does not support AudioContext"));
    }
    if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
      audioCtxRef.current = new AC();
    }
    const ctx = audioCtxRef.current;
    if (ctx.state === "suspended") await ctx.resume().catch(() => {});

    const src = ctx.createMediaStreamSource(stream);
    const proc = ctx.createScriptProcessor(4096, 1, 1);
    const muteGain = ctx.createGain();
    muteGain.gain.value = 0;

    proc.onaudioprocess = (ev) => {
      const mode = captureModeRef.current;
      if (mode === "off" || !openRef.current) return;

      const input = ev.inputBuffer.getChannelData(0);
      let sum = 0;
      for (let i = 0; i < input.length; i++) sum += input[i] * input[i];
      const rms = Math.sqrt(sum / input.length);
      const level = Math.min(1, rms * 5.2);
      setMicLevel((prev) => prev * 0.6 + level * 0.4);

      const copy = new Float32Array(input.length);
      copy.set(input);
      const nowMs = Date.now();

      if (mode === "tap") {
        pcmChunksRef.current.push(copy);
        // Safety cap 45s
        if (nowMs - tapStartMsRef.current > 45000) {
          const chunks = pcmChunksRef.current;
          captureModeRef.current = "off";
          pcmChunksRef.current = [];
          const wav = encodeChunksToWav16k(chunks, ctx.sampleRate);
          if (wav) submitWavBlobRef.current?.(wav);
        }
        return;
      }

      if (mode === "vad") {
        const vs = vadStateRef.current;
        // Maintain ~400ms pre-roll buffer (5 frames * ~85ms at 48kHz)
        preRollRef.current.push(copy);
        if (preRollRef.current.length > 6) preRollRef.current.shift();

        // First ~5 frames calibrate cabin ambient noise floor
        if (vs.calibFrames < 5) {
          vs.noiseFloor = vs.calibFrames === 0 ? Math.max(0.008, rms) : vs.noiseFloor * 0.6 + rms * 0.4;
          vs.calibFrames += 1;
          return;
        }

        const speechThresh = Math.max(0.026, vs.noiseFloor * 2.5);
        const holdThresh = Math.max(0.017, vs.noiseFloor * 1.75);

        if (!vs.speechActive) {
          if (rms > speechThresh) {
            vs.aboveCount += 1;
            if (vs.aboveCount >= 2) {
              vs.speechActive = true;
              vs.speechStartMs = nowMs;
              vs.lastSpeechMs = nowMs;
              pcmChunksRef.current = [...preRollRef.current];
              setVadSpeaking(true);
              setWaitHint(trStatic("听着呢，说完停顿 1 秒自动发…", "Listening — pause 1s after speaking to send automatically…"));
            }
          } else {
            vs.aboveCount = 0;
            // Slowly adapt ambient car cabin noise floor while silent
            vs.noiseFloor = vs.noiseFloor * 0.94 + Math.min(rms, 0.08) * 0.06;
          }
        } else {
          pcmChunksRef.current.push(copy);
          if (rms > holdThresh) {
            vs.lastSpeechMs = nowMs;
          }
          const spokenDur = nowMs - vs.speechStartMs;
          const silenceDur = nowMs - vs.lastSpeechMs;
          const needSilence = spokenDur < 1800 ? 1350 : 1050;
          if (silenceDur >= needSilence || spokenDur > 35000) {
            const chunks = pcmChunksRef.current;
            captureModeRef.current = "off";
            pcmChunksRef.current = [];
            preRollRef.current = [];
            vs.speechActive = false;
            vs.aboveCount = 0;
            setVadSpeaking(false);
            setMicLevel(0);
            if (spokenDur >= 420) {
              const wav = encodeChunksToWav16k(chunks, ctx.sampleRate);
              if (wav) submitWavBlobRef.current?.(wav);
            } else {
              // Too brief (likely a road bump / click) — quietly keep listening!
              captureModeRef.current = "vad";
              setWaitHint(trStatic("免提待命中，直接开口说…", "Hands-free ready — just start speaking…"));
            }
          }
        }
      }
    };

    src.connect(proc);
    proc.connect(muteGain);
    muteGain.connect(ctx.destination);

    micStreamRef.current = stream;
    micSourceRef.current = src;
    micProcRef.current = proc;
    micMuteGainRef.current = muteGain;
    return true;
  }, [stopSpeechRecognition]);

  const drainTtsQueue = useCallback(async () => {
    if (ttsPlayingRef.current) return;
    ttsPlayingRef.current = true;
    const myGen = ttsGenRef.current;

    try {
      while (ttsQueueRef.current.length > 0 && ttsGenRef.current === myGen && openRef.current) {
        const item = ttsQueueRef.current.shift();
        if (!item) continue;

        let audioBuf = null;
        try {
          audioBuf = await item.promise;
        } catch (err) {
          if (ttsGenRef.current === myGen && openRef.current && err?.name !== "AbortError") {
            setErrorNote(
              trStatic(
                `语音合成失败：${err?.message || "网络异常"}`,
                `TTS failed: ${err?.message || "Network error"}`
              )
            );
          }
          audioBuf = null;
        }
        if (!audioBuf || audioBuf.byteLength === 0 || ttsGenRef.current !== myGen || !openRef.current) {
          continue;
        }

        // Strict zero-echo guard: pause all mic capture while AI speaks
        pausePcmCapture();
        stopSpeechRecognition();
        spokenCountRef.current += 1;
        setPhase("speaking");
        setWaitHint("");

        // Play through the ALREADY-UNLOCKED AudioContext (immune to mobile <audio> autoplay blocks!)
        let playedViaWebAudio = false;
        try {
          const AC = window.AudioContext || window.webkitAudioContext;
          if (AC) {
            if (!audioCtxRef.current || audioCtxRef.current.state === "closed") {
              audioCtxRef.current = new AC();
            }
            const ctx = audioCtxRef.current;
            if (ctx.state === "suspended") await ctx.resume();
            const decoded = await ctx.decodeAudioData(audioBuf.slice(0));
            if (ttsGenRef.current !== myGen || !openRef.current) continue;

            await new Promise((resolve) => {
              if (ttsGenRef.current !== myGen || !openRef.current) {
                resolve();
                return;
              }
              const src = ctx.createBufferSource();
              src.buffer = decoded;
              src.connect(ctx.destination);
              currentAudioNodeRef.current = src;
              src.onended = () => {
                if (currentAudioNodeRef.current === src) currentAudioNodeRef.current = null;
                try {
                  src.disconnect();
                } catch (_) {}
                resolve();
              };
              src.start(0);
            });
            playedViaWebAudio = true;
          }
        } catch (_) {
          playedViaWebAudio = false;
        }

        if (!playedViaWebAudio && ttsGenRef.current === myGen && openRef.current) {
          // Fallback to <audio> element if WebAudio decode fails
          const blobUrl = URL.createObjectURL(new Blob([audioBuf], { type: "audio/mpeg" }));
          if (!audioElRef.current) {
            const a = new Audio();
            a.preload = "auto";
            a.playsInline = true;
            audioElRef.current = a;
          }
          const a = audioElRef.current;
          item.blobUrl = blobUrl;

          await new Promise((resolve) => {
            if (ttsGenRef.current !== myGen || !openRef.current) {
              resolve();
              return;
            }
            let done = false;
            const finish = () => {
              if (done) return;
              done = true;
              a.onended = null;
              a.onerror = null;
              resolve();
            };
            a.onended = finish;
            a.onerror = finish;
            a.src = blobUrl;
            a.play().catch((playErr) => {
              if (ttsGenRef.current === myGen && openRef.current) {
                setErrorNote(
                  trStatic(
                    `浏览器拦截自动播放 (${playErr?.name || "blocked"})，点「重播」即可听`,
                    `Browser blocked autoplay (${playErr?.name || "blocked"}) — tap "Replay" to listen`
                  )
                );
              }
              finish();
            });
          });

          try {
            URL.revokeObjectURL(blobUrl);
          } catch (_) {}
          item.blobUrl = null;
        }
      }
    } finally {
      ttsPlayingRef.current = false;
      if (ttsQueueRef.current.length > 0 && ttsGenRef.current === myGen && openRef.current) {
        drainTtsQueue();
      } else if (ttsGenRef.current === myGen && openRef.current && !voiceRunningRef.current && activeTurnRef.current) {
        activeTurnRef.current = false;
        setPhase("idle");
        if ((inputModeRef.current === "handsfree" || inputModeRef.current === "sr") && !mutedRef.current) {
          setTimeout(() => {
            if (
              openRef.current &&
              !mutedRef.current &&
              (inputModeRef.current === "handsfree" || inputModeRef.current === "sr") &&
              phaseRef.current === "idle" &&
              !voiceRunningRef.current
            ) {
              startListeningRef.current?.();
            }
          }, 300);
        }
      }
    }
  }, [pausePcmCapture, stopSpeechRecognition]);

  const enqueueTtsSentence = useCallback(
    (sentenceText) => {
      const clean = String(sentenceText || "").trim();
      if (!clean) return;
      if (undercover && !undercoverConfirmed) return;
      const myGen = ttsGenRef.current;
      const cfg = voiceCfgRef.current;
      const ctrl = new AbortController();
      ttsAbortListRef.current.push(ctrl);

      const promise = fetch(appUrl("/api/voice/tts"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text: clean,
          voice: cfg.voice,
          rate: cfg.rate,
          pitch: cfg.pitch,
        }),
        signal: ctrl.signal,
      }).then(async (res) => {
        if (!res.ok) {
          let detail = `HTTP ${res.status}`;
          try {
            const j = await res.json();
            if (j?.detail) detail = j.detail;
          } catch (_) {}
          throw new Error(detail);
        }
        const buf = await res.arrayBuffer();
        if (ttsGenRef.current !== myGen || !openRef.current) return null;
        return buf;
      });

      ttsQueueRef.current.push({ text: clean, promise, blobUrl: null });
      drainTtsQueue();
    },
    [drainTtsQueue, undercover, undercoverConfirmed]
  );

  const dispatchVoiceTurn = useCallback(
    async ({ text = "", isFollowupMerge = false }) => {
      const clean = String(text || "").trim();
      if (!clean) {
        setPhase("idle");
        return;
      }

      setErrorNote("");
      setWaitHint("");
      stopTtsPlayback();
      if (!isFollowupMerge) {
        playCue("sent");
      }

      consumedCharsRef.current = 0;
      spokenCountRef.current = 0;
      activeTurnRef.current = true;
      lastSentUtteranceRef.current = clean;
      lastSentAtRef.current = Date.now();
      setLastUserLine(clean);
      setLiveTranscript("");
      setAiCaption("");
      setPhase("thinking");

      try {
        const data = await api("/api/voice/turn", {
          method: "POST",
          body: JSON.stringify({ text: clean }),
        });
        applyVoiceState(data);
      } catch (err) {
        activeTurnRef.current = false;
        setPhase("idle");
        setErrorNote(err?.message || trStatic("发送语音失败", "Failed to send voice message"));
      }
    },
    [applyVoiceState, playCue, stopTtsPlayback]
  );

  // Single-roundtrip 16kHz WAV submit -> POST /api/voice/turn (isolated in RAM, zero raw WAV clutter in main chat!)
  const submitWavBlob = useCallback(
    async (wavBlob) => {
      if (!openRef.current || !wavBlob || wavBlob.size < 3200) {
        setWaitHint(trStatic("声音太短了，再说一遍吧", "Audio too short — please try again"));
        setPhase("idle");
        return;
      }

      setErrorNote("");
      setWaitHint(trStatic("正在听你说…", "Processing your voice…"));
      stopTtsPlayback();
      playCue("sent");

      consumedCharsRef.current = 0;
      spokenCountRef.current = 0;
      activeTurnRef.current = true;
      lastSentUtteranceRef.current = "";
      lastSentAtRef.current = Date.now();
 setLastUserLine(trStatic("语音已发出", "Voice sent"));
      setLiveTranscript("");
      setAiCaption("");
      setPhase("thinking");

      try {
        const res = await fetch(appUrl(`/api/voice/turn?filename=voice-${Date.now()}.wav`), {
          method: "POST",
          headers: { "Content-Type": "audio/wav" },
          body: wavBlob,
        });
        if (res.status === 401) {
          window.location.href = appUrl("login");
          return;
        }
        const data = await res.json();
        if (!res.ok) throw new Error(data?.detail || `HTTP ${res.status}`);
        if (data?.empty) {
          activeTurnRef.current = false;
          setPhase("idle");
          setWaitHint(trStatic("没听清刚才那句，再说一遍吧", "Didn't catch that — please say it again"));
          return;
        }
        if (data?.transcribed_text) {
          setLastUserLine(data.transcribed_text);
        }
        applyVoiceState(data);
      } catch (err) {
        activeTurnRef.current = false;
        setPhase("idle");
        setErrorNote(trStatic(`发送语音失败：${err.message}`, `Failed to send voice: ${err.message}`));
      }
    },
    [applyVoiceState, playCue, stopTtsPlayback]
  );

  useEffect(() => {
    submitWavBlobRef.current = submitWavBlob;
  }, [submitWavBlob]);

  // Optional Browser SpeechRecognition mode (NEVER opens getUserMedia simultaneously!)
  const startSpeechRecognitionOnly = useCallback(() => {
    const Ctor = getSpeechRecognitionCtor();
    if (!Ctor) {
      setErrorNote(
        trStatic(
          "当前浏览器不支持内置语音转文字，已为你切回「车载点按」（原生录音，无需 Google 服务）",
          "Built-in speech recognition is unavailable — switched back to \"Tap to Talk\" (native mic, no Google services required)"
        )
      );
      setInputMode("tap");
      inputModeRef.current = "tap";
      return false;
    }
    teardownMicGraph();
    stopSpeechRecognition();
    finalBufRef.current = "";
    interimBufRef.current = "";
    setLiveTranscript("");
    setWaitHint(trStatic("实时字幕识别中…", "Live transcription active…"));
    setErrorNote("");

    const sr = new Ctor();
    sr.lang = "zh-CN";
    sr.continuous = true;
    sr.interimResults = true;
    sr.maxAlternatives = 1;
    srRef.current = sr;

    sr.onresult = (ev) => {
      if (!openRef.current || srRef.current !== sr) return;
      let fin = "";
      let inter = "";
      for (let i = 0; i < ev.results.length; i++) {
        const seg = ev.results[i][0]?.transcript || "";
        if (ev.results[i].isFinal) fin += seg;
        else inter += seg;
      }
      finalBufRef.current = fin;
      interimBufRef.current = inter;
      const combined = (fin + inter).trim();
      setLiveTranscript(combined);

      if (combined) {
        clearSilenceTimer();
        const delay = computeSilenceDelayMs(combined);
        setWaitHint(INCOMPLETE_TAIL_RE.test(combined) ? trStatic("听着呢，你接着说…", "Listening, go on…") : "");
        silenceTimerRef.current = setTimeout(() => {
          if (srRef.current !== sr || !openRef.current) return;
          const utter = (finalBufRef.current + interimBufRef.current).trim();
          if (!utter) return;
          stopSpeechRecognition();
          const canMerge =
            phaseRef.current === "thinking" &&
            spokenCountRef.current === 0 &&
            lastSentUtteranceRef.current &&
            Date.now() - lastSentAtRef.current < 6000;
          if (canMerge) {
            dispatchVoiceTurn({ text: `${lastSentUtteranceRef.current}，${utter}`, isFollowupMerge: true });
          } else {
            dispatchVoiceTurn({ text: utter });
          }
        }, delay);
      }
    };

    sr.onerror = (ev) => {
      const code = String(ev?.error || "unknown");
      if (code === "no-speech" || code === "aborted") return;
      stopSpeechRecognition();
      // Domestic Android / HarmonyOS phones block Google Speech service -> auto fallback to pure WebAudio WAV!
      setErrorNote(
        trStatic(
          `浏览器内置转写不可用 (${code})，已自动切到「车载点按」原生麦克风录音`,
          `Browser speech recognition unavailable (${code}) — switched to native "Tap to Talk"`
        )
      );
      setInputMode("tap");
      inputModeRef.current = "tap";
      setPhase("idle");
    };

    sr.onend = () => {
      if (srRef.current !== sr) return;
      srRef.current = null;
      if (openRef.current && !mutedRef.current && inputModeRef.current === "sr" && phaseRef.current === "listening") {
        const leftover = (finalBufRef.current + interimBufRef.current).trim();
        if (leftover) {
          clearSilenceTimer();
          dispatchVoiceTurn({ text: leftover });
        } else {
          setPhase("idle");
        }
      }
    };

    try {
      sr.start();
      setPhase("listening");
      return true;
    } catch (err) {
      srRef.current = null;
      setErrorNote(
        trStatic(
          `浏览器内置转写启动失败 (${err?.name || "error"})，请切到「车载点按」或「智能免提」`,
          `Failed to start browser speech recognition (${err?.name || "error"}) — switch to "Tap to Talk" or "Hands-Free"`
        )
      );
      return false;
    }
  }, [clearSilenceTimer, dispatchVoiceTurn, stopSpeechRecognition, teardownMicGraph]);

  // Unified start listening
  const startListening = useCallback(async () => {
    if (!openRef.current || mutedRef.current) return;
    unlockAudio();
    setErrorNote("");
    const mode = inputModeRef.current;

    if (mode === "sr") {
      startSpeechRecognitionOnly();
      return;
    }

    try {
      await ensureMicGraph();
      pcmChunksRef.current = [];
      preRollRef.current = [];
      if (mode === "handsfree") {
        vadStateRef.current = {
          noiseFloor: vadStateRef.current.noiseFloor || 0.014,
          calibFrames: 0,
          speechActive: false,
          speechStartMs: 0,
          lastSpeechMs: 0,
          aboveCount: 0,
        };
        captureModeRef.current = "vad";
        setVadSpeaking(false);
        setWaitHint(
          trStatic("免提已开启，直接开口说话（停顿 1 秒自动发）…", "Hands-free active — just speak (auto-sends after 1s pause)…")
        );
      } else {
        tapStartMsRef.current = Date.now();
        captureModeRef.current = "tap";
        setWaitHint(trStatic("正在录音… 说完再点一下下方大区发送", "Recording… Tap the large pad below when finished"));
      }
      setPhase("listening");
    } catch (err) {
      const code = err?.name || "MicError";
      const detail = err?.message || String(err || "");
      setErrorNote(trStatic(`无法打开麦克风 [${code}]：${detail}`, `Cannot open microphone [${code}]: ${detail}`));
      setPhase("idle");
    }
  }, [ensureMicGraph, startSpeechRecognitionOnly, unlockAudio]);

  useEffect(() => {
    startListeningRef.current = startListening;
  }, [startListening]);

  const handleInterrupt = useCallback(
    async (andListen = true) => {
      unlockAudio();
      playCue("interrupt");
      activeTurnRef.current = false;
      stopTtsPlayback();
      pausePcmCapture();
      stopSpeechRecognition();
      if (voiceRunningRef.current) {
        api("/api/voice/cancel", { method: "POST" })
          .then((st) => applyVoiceState(st))
          .catch(() => {});
      }
      setWaitHint("");
      setPhase("idle");
      if (andListen && !mutedRef.current) {
        await startListening();
      }
    },
    [applyVoiceState, pausePcmCapture, playCue, startListening, stopSpeechRecognition, stopTtsPlayback, unlockAudio]
  );

  // Hang up & ask backend to summarize the whole call into ONE crisp paragraph in main chat
  const handleHangup = useCallback(() => {
    const hadTurns = voiceTurnsCountRef.current > 0 || activeTurnRef.current || voiceRunningRef.current;
    activeTurnRef.current = false;
    stopTtsPlayback();
    stopSpeechRecognition();
    teardownMicGraph();
    onClose?.();
    if (hadTurns) {
      api("/api/voice/end", { method: "POST" })
        .then((res) => {
          if (res?.chat) onApplyChatState?.(res.chat);
          if (res?.summarizing) {
            toast?.(trStatic("通话已结束，正在生成一段话小结…", "Call ended — generating a brief summary…"));
            onRefreshAfterCall?.();
          }
        })
        .catch(() => {});
    }
  }, [onApplyChatState, onClose, onRefreshAfterCall, stopSpeechRecognition, stopTtsPlayback, teardownMicGraph, toast]);

  // Huge Car Blind-Tap Pad (runs 100% synchronously inside user tap gesture!)
  const handleMainPadTap = useCallback(async () => {
    unlockAudio();
    if (undercover && !undercoverConfirmed) {
      setUndercoverConfirmed(true);
    }

    // 1) Speaking or thinking -> instant barge-in interrupt & start listening!
    if (phaseRef.current === "speaking" || phaseRef.current === "thinking") {
      await handleInterrupt(true);
      return;
    }

    // 2) Currently listening -> immediate 0ms send!
    if (phaseRef.current === "listening") {
      if (inputModeRef.current === "sr") {
        const utter = (finalBufRef.current + interimBufRef.current).trim();
        stopSpeechRecognition();
        if (utter) dispatchVoiceTurn({ text: utter });
        else {
          setPhase("idle");
          setWaitHint(trStatic("没录到声音，再点一下开始说", "No audio captured — tap again to speak"));
        }
        return;
      }
      const chunks = pcmChunksRef.current;
      const sampleRate = audioCtxRef.current?.sampleRate || 48000;
      pausePcmCapture();
      if (chunks.length > 0) {
        const wav = encodeChunksToWav16k(chunks, sampleRate);
        if (wav) {
          await submitWavBlob(wav);
          return;
        }
      }
      setPhase("idle");
      setWaitHint(trStatic("刚才还没录到声音，点一下重说吧", "No audio recorded yet — tap to try again"));
      return;
    }

    // 3) Idle -> open mic inside direct user gesture & start listening!
    if (mutedRef.current) {
      setMuted(false);
      mutedRef.current = false;
    }
    playCue("start");
    await startListening();
  }, [
    dispatchVoiceTurn,
    handleInterrupt,
    pausePcmCapture,
    playCue,
    startListening,
    stopSpeechRecognition,
    submitWavBlob,
    undercover,
    undercoverConfirmed,
    unlockAudio,
  ]);

  // Stream isolated voice assistant text -> sentence splitter -> parallel TTS pipeline
  useEffect(() => {
    if (!open || !activeTurnRef.current) return;

    if (voiceStreaming && typeof voiceStreaming.content === "string") {
      const full = voiceStreaming.content;
      setAiCaption(full);
      const { chunks, nextConsumed } = extractSpeakableChunks(full, consumedCharsRef.current, false);
      if (chunks.length > 0) {
        consumedCharsRef.current = nextConsumed;
        for (const ch of chunks) enqueueTtsSentence(ch);
      }
      return;
    }

    if (!voiceRunning && voiceLastReply && voiceLastReply.turn_seq === activeTurnSeqRef.current) {
      const full = String(voiceLastReply.content || "");
      setAiCaption(full);
      if (!voiceLastReply.error && full) {
        const { chunks, nextConsumed } = extractSpeakableChunks(full, consumedCharsRef.current, true);
        consumedCharsRef.current = nextConsumed;
        for (const ch of chunks) enqueueTtsSentence(ch);
      }
      if (!ttsPlayingRef.current && ttsQueueRef.current.length === 0) {
        activeTurnRef.current = false;
        setPhase("idle");
        if ((inputModeRef.current === "handsfree" || inputModeRef.current === "sr") && !mutedRef.current) {
          setTimeout(() => {
            if (
              openRef.current &&
              !mutedRef.current &&
              (inputModeRef.current === "handsfree" || inputModeRef.current === "sr") &&
              phaseRef.current === "idle"
            ) {
              startListeningRef.current?.();
            }
          }, 300);
        }
      }
    }
  }, [open, voiceStreaming, voiceRunning, voiceLastReply, enqueueTtsSentence]);

  // Load config & wake lock on open (NEVER auto-start mic asynchronously without user tap!)
  useEffect(() => {
    if (!open) {
      activeTurnRef.current = false;
      activeTurnSeqRef.current = 0;
      consumedCharsRef.current = 0;
      stopTtsPlayback();
      stopSpeechRecognition();
      teardownMicGraph();
      if (previewBlobUrlRef.current) {
        try {
          URL.revokeObjectURL(previewBlobUrlRef.current);
        } catch (_) {}
        previewBlobUrlRef.current = null;
      }
      if (audioElRef.current) {
        try {
          audioElRef.current.pause();
          audioElRef.current.removeAttribute("src");
          audioElRef.current.load();
        } catch (_) {}
      }
      if (audioCtxRef.current && audioCtxRef.current.state !== "closed") {
        audioCtxRef.current.close().catch(() => {});
        audioCtxRef.current = null;
      }
      setPhase("idle");
      setLiveTranscript("");
      setLastUserLine("");
      setAiCaption("");
      setVoiceRunning(false);
      setVoiceStatusDetail("");
      setVoiceStreaming(null);
      setVoiceLastReply(null);
      setVoiceTurnsCount(0);
      setPreviewingVoice("");
      setWaitHint("");
      setErrorNote("");
      setShowSettings(false);
      if (wakeLockRef.current) {
        wakeLockRef.current.release?.().catch(() => {});
        wakeLockRef.current = null;
      }
      return;
    }

    // Fresh visual state on every reopen
    setLastUserLine("");
    setAiCaption("");
    setVoiceStreaming(null);
    setVoiceLastReply(null);
    setVoiceTurnsCount(0);
    setErrorNote("");
    setWaitHint("");
    activeTurnSeqRef.current = 0;
    consumedCharsRef.current = 0;

    unlockAudio();
    setUndercoverConfirmed(!undercover);

    const acquireWakeLock = async () => {
      try {
        if ("wakeLock" in navigator) {
          wakeLockRef.current = await navigator.wakeLock.request("screen");
        }
      } catch (_) {}
    };
    acquireWakeLock();

    const onVisChange = () => {
      if (document.visibilityState === "visible" && openRef.current) {
        acquireWakeLock();
      }
    };
    document.addEventListener("visibilitychange", onVisChange);

    try {
      if ("mediaSession" in navigator) {
        navigator.mediaSession.setActionHandler("pause", () => {
          if (openRef.current) handleMainPadTap();
        });
        navigator.mediaSession.setActionHandler("play", () => {
          if (openRef.current) handleMainPadTap();
        });
      }
    } catch (_) {}

    let cancelled = false;
    // Pre-warm dedicated lightweight fast voice session (gemini-helium-low) silently!
    api("/api/voice/warm", { method: "POST" }).catch(() => {});
    api("/api/voice/config")
      .then((cfg) => {
        if (cancelled || !cfg) return;
        setVoiceCfg(cfg);
        setAdvDraft((prev) => ({
          ...prev,
          stt_api_url: cfg.stt_api_url || "",
          stt_model: cfg.stt_model || "whisper-large-v3-turbo",
          tts_provider: cfg.tts_provider || "edge",
          tts_api_url: cfg.tts_api_url || "",
          tts_api_model: cfg.tts_api_model || "tts-1",
          tts_api_voice: cfg.tts_api_voice || "alloy",
        }));
        const saved = cfg.input_mode;
        const validMode = saved === "handsfree" || saved === "tap" || (saved === "sr" && srSupported) ? saved : "tap";
        setInputMode(validMode);
        inputModeRef.current = validMode;
      })
      .catch(() => {});

    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", onVisChange);
      try {
        if ("mediaSession" in navigator) {
          navigator.mediaSession.setActionHandler("pause", null);
          navigator.mediaSession.setActionHandler("play", null);
        }
      } catch (_) {}
    };
  }, [open, srSupported, undercover, unlockAudio, stopTtsPlayback, stopSpeechRecognition, teardownMicGraph]);

  const saveVoicePatch = async (patch) => {
    try {
      const updated = await api("/api/voice/config", {
        method: "PATCH",
        body: JSON.stringify(patch),
      });
      setVoiceCfg(updated);
      return updated;
    } catch (err) {
      toast?.(tr(`保存语音设置失败: ${err.message}`, `Failed to save voice settings: ${err.message}`), "warn");
      return null;
    }
  };

  const handleSwitchMode = async (nextMode) => {
    unlockAudio();
    if (nextMode === "sr" && !srSupported) {
      toast?.(
        tr(
          "当前手机浏览器不支持内置转写，请使用「车载点按」或「智能免提」",
          "Built-in browser transcription is unsupported here — please use \"Tap to Talk\" or \"Hands-Free\""
        ),
        "warn"
      );
      return;
    }
    pausePcmCapture();
    stopSpeechRecognition();
    setWaitHint("");
    setErrorNote("");
    setInputMode(nextMode);
    inputModeRef.current = nextMode;
    saveVoicePatch({ input_mode: nextMode });
    if (phaseRef.current === "listening") {
      setPhase("idle");
    }
  };

  const handlePreviewVoice = async (v) => {
    unlockAudio();
    stopTtsPlayback();
    setPreviewingVoice(v.id);
    try {
      const res = await fetch(appUrl("/api/voice/tts"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text:
            v.sample ||
            tr("好呀，路上慢点开，电脑那边我帮你盯着呢。", "Sure thing, drive safe — I'll keep an eye on your computer."),
          voice: v.id,
          rate: voiceCfg.rate || v.default_rate || "+6%",
          pitch: voiceCfg.pitch || "+0Hz",
        }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const blob = await res.blob();
      if (previewBlobUrlRef.current) {
        try {
          URL.revokeObjectURL(previewBlobUrlRef.current);
        } catch (_) {}
        previewBlobUrlRef.current = null;
      }
      const url = URL.createObjectURL(blob);
      previewBlobUrlRef.current = url;
      if (!audioElRef.current) {
        audioElRef.current = new Audio();
      }
      const a = audioElRef.current;
      const cleanupPreview = () => {
        if (previewBlobUrlRef.current === url) previewBlobUrlRef.current = null;
        try {
          URL.revokeObjectURL(url);
        } catch (_) {}
        setPreviewingVoice("");
      };
      a.onended = cleanupPreview;
      a.onerror = cleanupPreview;
      a.src = url;
      await a.play();
    } catch (err) {
      setPreviewingVoice("");
      toast?.(tr(`试听失败: ${err.message}`, `Preview failed: ${err.message}`), "warn");
    }
  };

  if (!open) return null;

  const curVoiceObj = (voiceCfg.voices || []).find((v) => v.id === voiceCfg.voice);
  const orbScale = phase === "listening" ? 1 + micLevel * 0.28 : phase === "speaking" ? 1.08 : 1;

  const statusHeadline =
    undercover && !undercoverConfirmed
      ? <><Icon name="glasses" size={13} /> {tr("卧底模式已静音保护", " Undercover Mode — Audio Muted")}</>
      : phase === "listening"
      ? inputMode === "handsfree"
        ? vadSpeaking
          ? <><Icon name="mic" size={13} /> {tr("正在收音中…", " Capturing voice…")}</>
          : <><Icon name="headphones" size={13} /> {tr("免提监听中，直接开口说", " Hands-free listening — just speak")}</>
        : inputMode === "sr"
        ? <><Icon name="type" size={13} /> {tr("实时转写中…", " Live transcribing…")}</>
        : <><Icon name="mic" size={13} /> {tr("录音中，说完点下方发送", " Recording — tap below to send")}</>
      : phase === "thinking"
      ? voiceStatusDetail || tr("正在想怎么回你…", "Thinking…")
      : phase === "speaking"
      ? tr(`${brand.name}正在说…`, `${brand.name} is speaking…`)
      : muted
      ? tr("麦克风已静音", "Microphone muted")
      : inputMode === "handsfree"
      ? tr("点下方开启免提监听", "Tap below to start hands-free")
      : tr("点下方大区开始说话", "Tap the pad below to speak");

  const mainPadLabel =
    undercover && !undercoverConfirmed
      ? <><Icon name="volume" size={13} /> {tr("确认环境安全，开启语音", " Safe to speak — enable audio")}</>
      : phase === "speaking"
      ? <><Icon name="hand" size={13} /> {tr("点一下打断并说话", " Tap to interrupt & speak")}</>
      : phase === "thinking"
      ? <><Icon name="hand" size={13} /> {tr("点一下打断重说", " Tap to interrupt & retry")}</>
      : phase === "listening"
      ? <><Icon name="upload" size={13} /> {tr("说完了 · 立刻发送", " Done · Send Now")}</>
      : inputMode === "handsfree"
      ? <><Icon name="mic" size={13} /> {tr("点一下开启免提", " Tap to Start Hands-Free")}</>
      : <><Icon name="mic" size={13} /> {tr("点一下开始说话", " Tap to Start Speaking")}</>;

  return (
    <div className="vc-overlay" role="dialog" aria-modal="true" aria-label={tr("语音通话", "Voice Call")}>
      {/* Top Bar */}
      <div className="vc-topbar">
        <div className="vc-peer">
          <img src={brand.avatar} alt={brand.name} className="vc-avatar" />
          <div className="vc-peer-meta">
            <div className="vc-peer-name">
              {undercover ? tr("系统语音通话", "System Voice Call") : tr(`${brand.name} · 语音通话`, `${brand.name} · Voice Call`)}
            </div>
            <div className="vc-peer-sub">
              {curVoiceObj ? `${curVoiceObj.name} (${voiceCfg.rate})` : voiceCfg.voice}
              {voiceCfg.effective_voice_model ? ` · ${voiceCfg.effective_voice_model}` : ""}
            </div>
          </div>
        </div>
        <div className="vc-top-acts">
          <button
            type="button"
            className={`btn btn-xs ${showSettings ? "btn-primary" : "btn-ghost"}`}
            onClick={() => setShowSettings((v) => !v)}
          >
            <Icon name="settings" size={14} /> {tr("音色", " Voice")}
          </button>
          <button type="button" className="btn btn-xs btn-danger" onClick={handleHangup}>
            {tr("挂断", "Hang Up")}
          </button>
        </div>
      </div>

      {/* Mode Switcher: Car Blind-Tap (default) | Hands-Free Native VAD | Browser SR */}
      <div className="vc-mode-bar">
        {[
          ["tap", "hand", tr("车载点按", "Tap to Talk")],
          ["handsfree", "mic", tr("智能免提", "Hands-Free")],
          ["sr", "type", tr("实时字幕", "Live Captions")],
        ].map(([k, ic, lbl]) => (
          <button
            key={k}
            type="button"
            className={`vc-mode-pill ${inputMode === k ? "active" : ""}`}
            onClick={() => handleSwitchMode(k)}
          >
            <Icon name={ic} size={13} /> {lbl}
          </button>
        ))}
      </div>

      {/* Inline Voice & Speed Settings Panel */}
      {showSettings && (
        <div className="vc-settings-panel">
          <div className="vc-set-section">
            <div className="vc-set-title">
              {tr("选择自然音色（零本地显存 · 云端神经语音）", "Select Neural Voice (zero local VRAM · cloud TTS)")}
            </div>
            <div className="vc-voice-grid">
              {(voiceCfg.voices || []).map((v) => {
                const active = voiceCfg.voice === v.id && voiceCfg.tts_provider !== "openai_compat";
                return (
                  <div
                    key={v.id}
                    className={`vc-voice-card ${active ? "active" : ""}`}
                    onClick={() => saveVoicePatch({ tts_provider: "edge", voice: v.id, rate: v.default_rate || "+6%" })}
                  >
                    <div className="vc-voice-info">
                      <strong>{v.name}</strong>
                      <span>{v.tag}</span>
                    </div>
                    <button
                      type="button"
                      className="btn btn-xs btn-ghost"
                      onClick={(e) => {
                        e.stopPropagation();
                        handlePreviewVoice(v);
                      }}
                    >
                      {previewingVoice === v.id ? <Icon name="volume" size={13} /> : tr("试听", "Preview")}
                    </button>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="vc-set-row">
            <span className="vc-set-label">{tr("语速", "Speed")}</span>
            <div className="vc-speed-pills">
              {SPEED_OPTIONS.map((sp) => (
                <button
                  key={sp.rate}
                  type="button"
                  className={`vc-mini-pill ${voiceCfg.rate === sp.rate ? "active" : ""}`}
                  onClick={() => saveVoicePatch({ rate: sp.rate })}
                >
                  {tr(sp.zh, sp.en)}
                </button>
              ))}
            </div>
          </div>

          <div className="vc-set-row">
            <span className="vc-set-label">{tr("语音模型", "Voice Model")}</span>
            <select
              className="vc-select"
              value={voiceCfg.voice_model || ""}
              onChange={(e) => saveVoicePatch({ voice_model: e.target.value })}
            >
              <option value="">
                {tr(
                  `自动选最快模型（当前：${voiceCfg.effective_voice_model || "auto"}）`,
                  `Auto-pick fastest model (current: ${voiceCfg.effective_voice_model || "auto"})`
                )}
              </option>
              {(availableModels || []).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name || m.id}
                </option>
              ))}
            </select>
          </div>

          <div className="vc-set-row">
            <label className="vc-check-label">
              <input
                type="checkbox"
                checked={Boolean(voiceCfg.beep_enabled)}
                onChange={(e) => saveVoicePatch({ beep_enabled: e.target.checked })}
              />
              <span>{tr("发句确认轻提示音（车上盲听确认已收到）", "Soft confirmation chime on send (eyes-free feedback)")}</span>
            </label>
          </div>

          <div className="vc-set-adv-toggle">
            <button type="button" className="btn btn-xs btn-ghost" onClick={() => setShowAdvancedApi((v) => !v)}>
              {showAdvancedApi
                ? tr("▾ 收起外接云端 API（可选）", "▾ Hide External Cloud APIs (optional)")
                : tr(
                    "▸ 进阶：接入真人级 TTS（Fish Audio / CosyVoice）或 Groq Whisper",
                    "▸ Advanced: Connect Lifelike TTS (Fish Audio / CosyVoice) or Groq Whisper"
                  )}
            </button>
          </div>

          {showAdvancedApi && (
            <div className="vc-adv-box">
              <div className="vc-adv-sub">
                {tr(
                  "① 真人级外接 TTS（Fish Audio / 硅基流动 CosyVoice / OpenAI gpt-4o-mini-tts）",
                  "① External TTS (Fish Audio / SiliconFlow CosyVoice / OpenAI gpt-4o-mini-tts)"
                )}
              </div>
              <div className="vc-adv-grid">
                <select
                  className="vc-select"
                  value={advDraft.tts_provider}
                  onChange={(e) => {
                    const p = e.target.value;
                    setAdvDraft((prev) => ({
                      ...prev,
                      tts_provider: p,
                      tts_api_url:
                        p === "fish_audio"
                          ? "https://api.fish.audio/v1/tts"
                          : p === "openai_compat" && !prev.tts_api_url
                          ? "https://api.siliconflow.cn/v1/audio/speech"
                          : prev.tts_api_url,
                      tts_api_model:
                        p === "fish_audio"
                          ? "s1"
                          : p === "openai_compat" && prev.tts_api_model === "tts-1"
                          ? "FunAudioLLM/CosyVoice2-0.5B"
                          : prev.tts_api_model,
                    }));
                  }}
                >
                  <option value="edge">{tr("免费 Edge 神经语音（默认）", "Free Edge Neural Voice (Default)")}</option>
                  <option value="fish_audio">{tr("Fish Audio（超自然拟人）", "Fish Audio (Lifelike)")}</option>
                  <option value="openai_compat">{tr("OpenAI 兼容（硅基流动 CosyVoice / OpenAI）", "OpenAI-Compatible (CosyVoice / OpenAI)")}</option>
                </select>
                <input
                  type="password"
                  placeholder={voiceCfg.has_tts_key ? tr("已配置 TTS Key（留空不变）", "TTS Key configured (leave blank to keep)") : "TTS API Key"}
                  value={advDraft.tts_api_key}
                  onChange={(e) => setAdvDraft((p) => ({ ...p, tts_api_key: e.target.value }))}
                />
              </div>
              {advDraft.tts_provider !== "edge" && (
                <>
                  <input
                    type="text"
                    placeholder="TTS Endpoint URL"
                    value={advDraft.tts_api_url}
                    onChange={(e) => setAdvDraft((p) => ({ ...p, tts_api_url: e.target.value }))}
                  />
                  <div className="vc-adv-grid">
                    <input
                      type="text"
                      placeholder={tr("模型名（如 s1）", "Model (e.g., s1)")}
                      value={advDraft.tts_api_model}
                      onChange={(e) => setAdvDraft((p) => ({ ...p, tts_api_model: e.target.value }))}
                    />
                    <input
                      type="text"
                      placeholder={tr("音色 ID / reference_id", "Voice ID / reference_id")}
                      value={advDraft.tts_api_voice}
                      onChange={(e) => setAdvDraft((p) => ({ ...p, tts_api_voice: e.target.value }))}
                    />
                  </div>
                </>
              )}

              <div className="vc-adv-sub" style={{ marginTop: 4 }}>
                {tr(
                  "② 云端抗噪 STT（可选，如 Groq Whisper；不填则默认由 agy 原生内联直听 WAV）",
                  "② Cloud Noise-Robust STT (optional, e.g., Groq Whisper; blank uses agy native inline WAV)"
                )}
              </div>
              <input
                type="text"
                placeholder={tr("API URL（OpenAI 兼容接口）", "OpenAI-compatible STT API URL")}
                value={advDraft.stt_api_url}
                onChange={(e) => setAdvDraft((p) => ({ ...p, stt_api_url: e.target.value }))}
              />
              <div className="vc-adv-grid">
                <input
                  type="password"
                  placeholder={voiceCfg.has_stt_key ? tr("已配置 STT Key（留空不变）", "STT Key configured (leave blank to keep)") : "STT API Key"}
                  value={advDraft.stt_api_key}
                  onChange={(e) => setAdvDraft((p) => ({ ...p, stt_api_key: e.target.value }))}
                />
                <input
                  type="text"
                  placeholder={tr("模型名（如 whisper-large-v3）", "Model (e.g., whisper-large-v3)")}
                  value={advDraft.stt_model}
                  onChange={(e) => setAdvDraft((p) => ({ ...p, stt_model: e.target.value }))}
                />
              </div>
              <div className="vc-adv-actions">
                <button
                  type="button"
                  className="btn btn-xs btn-primary"
                  onClick={async () => {
                    const useCloudStt = Boolean(advDraft.stt_api_url.trim() && (advDraft.stt_api_key.trim() || voiceCfg.has_stt_key));
                    await saveVoicePatch({
                      tts_provider: advDraft.tts_provider || "edge",
                      tts_api_url: advDraft.tts_api_url.trim(),
                      tts_api_key: advDraft.tts_api_key.trim() || undefined,
                      tts_api_model: advDraft.tts_api_model.trim() || "s1",
                      tts_api_voice: advDraft.tts_api_voice.trim(),
                      stt_provider: useCloudStt ? "openai_compat" : "browser",
                      stt_api_url: advDraft.stt_api_url.trim(),
                      stt_api_key: advDraft.stt_api_key.trim() || undefined,
                      stt_model: advDraft.stt_model.trim() || "whisper-large-v3-turbo",
                    });
                    setAdvDraft((p) => ({ ...p, stt_api_key: "", tts_api_key: "" }));
                    toast?.(tr("已保存云端语音接口设置", "Cloud voice API settings saved"));
                  }}
                >
                  {tr("保存接口", "Save API")}
                </button>
                {(voiceCfg.has_stt_key || voiceCfg.has_tts_key) && (
                  <button
                    type="button"
                    className="btn btn-xs btn-ghost"
                    onClick={() =>
                      saveVoicePatch({
                        tts_provider: "edge",
                        tts_api_key: "__CLEAR__",
                        stt_provider: "browser",
                        stt_api_key: "__CLEAR__",
                      })
                    }
                  >
                    {tr("恢复默认免费方案", "Reset to Free Default")}
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      )}

      {/* Center Stage: Live Breathing Orb + Captions */}
      <div className="vc-stage">
        <div className={`vc-orb phase-${phase}`} style={{ transform: `scale(${orbScale.toFixed(3)})` }}>
          <img src={brand.avatar} alt="" className="vc-orb-img" />
        </div>
        <div className="vc-status-line">{statusHeadline}</div>
        {waitHint && <div className="vc-wait-hint">{waitHint}</div>}
        {errorNote && <div className="vc-err-note"><Icon name="alert" size={14} /> {errorNote}</div>}

        <div className="vc-captions">
          {(liveTranscript || lastUserLine) && (
            <div className="vc-cap-user">
              <span className="vc-cap-tag">{tr("你", "You")}</span>
              <span>{liveTranscript || lastUserLine}</span>
            </div>
          )}
          {aiCaption && (
            <div className="vc-cap-ai">
              <span className="vc-cap-tag">{brand.name}</span>
              <span>{aiCaption}</span>
            </div>
          )}
        </div>
      </div>

      {/* Massive Car Blind-Tap Pad + Bottom Controls */}
      <div className="vc-controls">
        <button type="button" className={`vc-blind-pad phase-${phase}`} onClick={handleMainPadTap}>
          <span className="vc-pad-main">{mainPadLabel}</span>
          <span className="vc-pad-sub">
            {inputMode === "handsfree"
              ? tr(
                  "原生麦克风自适应降噪 VAD · 说完停顿自动发，播报中点此随时打断",
                  "Native adaptive-noise VAD · auto-sends after pause; tap anytime to interrupt"
                )
              : inputMode === "sr"
              ? tr(
                  "浏览器实时字幕识别（需 Safari / Google 语音服务）",
                  "Browser live speech recognition (requires Safari / Google Speech service)"
                )
              : tr(
                  "原生 16kHz 麦克风录音 · 无需 Google 服务，100% 免疫车噪",
                  "Native 16kHz mic capture · no Google services needed, immune to cabin noise"
                )}
          </span>
        </button>

        <div className="vc-bottom-bar">
          <button
            type="button"
            className={`vc-round-btn ${muted ? "is-muted" : ""}`}
            onClick={() => {
              const next = !muted;
              setMuted(next);
              mutedRef.current = next;
              if (next) {
                pausePcmCapture();
                stopSpeechRecognition();
                if (phaseRef.current === "listening") setPhase("idle");
              } else if (inputModeRef.current === "handsfree" && phaseRef.current === "idle") {
                startListening();
              }
            }}
          >
            <span><Icon name={muted ? "volume-off" : "mic"} size={14} /></span>
            <small>{muted ? tr("已静音", "Muted") : tr("麦克风", "Mic")}</small>
          </button>

          <button
            type="button"
            className="vc-round-btn"
            disabled={!aiCaption || phase === "thinking"}
            onClick={() => {
              unlockAudio();
              stopTtsPlayback();
              activeTurnRef.current = true;
              enqueueTtsSentence(aiCaption);
            }}
          >
            <span><Icon name="volume" size={14} /></span>
            <small>{tr("重播", "Replay")}</small>
          </button>

          <button
            type="button"
            className="vc-round-btn"
            disabled={phase !== "speaking" && phase !== "thinking"}
            onClick={() => handleInterrupt(false)}
          >
            <span><Icon name="stop" size={14} /></span>
            <small>{tr("闭嘴", "Stop")}</small>
          </button>

          <button type="button" className="vc-round-btn is-hangup" onClick={handleHangup}>
            <span><Icon name="phone" size={14} /></span>
            <small>{tr("挂断", "Hang Up")}</small>
          </button>
        </div>
      </div>
    </div>
  );
}
