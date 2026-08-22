"""VAD, endpointing aur barge-in (Part 9.3).

Teen alag cheezein hain, aur teeno alag tarah se galat hoti hain:
  VAD          — audio mein aawaz hai ya khaamoshi/shor
  Endpointing  — user ka turn khatam hua ya nahi (bahut jaldi = kaat dena,
                 bahut der = har jawab mein thehraav)
  Barge-in     — bot bol raha ho aur user bole to bot ka turant chup hona

Yeh energy-based VAD hai — sasta aur predictable. Production mein iski jagah
Silero/WebRTC VAD aata hai (interface wahi rehta hai). Adaptive noise floor
isliye hai ki telephony line ka shor har call mein alag hota hai.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from app.config import Settings, get_settings
from app.voice.audio import rms_energy


class VadEvent(str, Enum):
    SPEECH_START = "speech_start"
    SPEECH_CONTINUE = "speech_continue"
    SPEECH_END = "speech_end"  # endpoint — turn khatam
    SILENCE = "silence"
    LONG_SILENCE = "long_silence"  # user chup hai — "kya aap line par hain?"


@dataclass
class VadState:
    speaking: bool = False
    speech_frames: int = 0
    silence_frames: int = 0
    total_silence_frames: int = 0
    noise_floor: float = 0.004
    last_energy: float = 0.0


@dataclass
class EnergyVAD:
    settings: Settings = field(default_factory=get_settings)
    state: VadState = field(default_factory=VadState)

    @property
    def frame_ms(self) -> int:
        return self.settings.frame_ms

    def _threshold(self) -> float:
        """Adaptive: shor badhe to threshold bhi badhe, warna shor ko boli
        samajhkar STT ko kachra bhejenge (Part 9.3)."""
        return max(self.settings.vad_energy_threshold, self.state.noise_floor * 3.0)

    def process(self, frame: bytes) -> VadEvent:
        s = self.settings
        st = self.state
        energy = rms_energy(frame)
        st.last_energy = energy
        is_speech = energy > self._threshold()

        if not is_speech:
            # noise floor sirf khaamoshi mein seekho
            st.noise_floor = 0.95 * st.noise_floor + 0.05 * energy

        if is_speech:
            st.speech_frames += 1
            st.silence_frames = 0
            st.total_silence_frames = 0
            if not st.speaking and st.speech_frames >= s.vad_start_frames:
                st.speaking = True
                return VadEvent.SPEECH_START
            return VadEvent.SPEECH_CONTINUE if st.speaking else VadEvent.SILENCE

        st.speech_frames = 0
        st.silence_frames += 1
        st.total_silence_frames += 1

        if st.speaking:
            if st.silence_frames * self.frame_ms >= s.endpoint_silence_ms:
                st.speaking = False
                st.silence_frames = 0
                return VadEvent.SPEECH_END
            return VadEvent.SPEECH_CONTINUE  # thoda ruka hai, turn abhi khatam nahi

        if st.total_silence_frames * self.frame_ms >= s.max_silence_before_prompt_ms:
            st.total_silence_frames = 0
            return VadEvent.LONG_SILENCE

        return VadEvent.SILENCE

    def reset(self) -> None:
        floor = self.state.noise_floor
        self.state = VadState(noise_floor=floor)


@dataclass
class BargeInDetector:
    """Bot bolte waqt user ki aawaz pakadna — echo se bachte hue.

    Sabse bada takneeki jaal (doc): bot ki apni aawaz mic mein wapas aati hai
    aur VAD use "user bol raha hai" samajh leta hai, jisse bot khud ko kaatta
    rehta hai. Isliye:
      * jab hum TTS bhej rahe hain, threshold ooncha kar dete hain
      * kam se kam barge_in_min_speech_ms tak lagatar aawaz chahiye
    Asli AEC provider-side ya WebRTC AEC se hota hai — yeh uska safety net hai.
    """

    settings: Settings = field(default_factory=get_settings)
    echo_energy: float = 0.0
    consecutive_ms: int = 0

    def note_outgoing(self, pcm: bytes) -> None:
        """Jo audio hum bhej rahe hain uska level yaad rakho — echo ka anumaan."""
        self.echo_energy = max(self.echo_energy * 0.6, rms_energy(pcm))

    def decay(self) -> None:
        self.echo_energy *= 0.8

    def check(self, frame: bytes, *, bot_speaking: bool) -> bool:
        if not bot_speaking:
            self.consecutive_ms = 0
            return False
        s = self.settings
        threshold = max(s.vad_energy_threshold * 2.0, self.echo_energy * 1.8)
        if rms_energy(frame) > threshold:
            self.consecutive_ms += s.frame_ms
        else:
            self.consecutive_ms = max(0, self.consecutive_ms - s.frame_ms)
        if self.consecutive_ms >= s.barge_in_min_speech_ms:
            self.consecutive_ms = 0
            return True
        return False

    def reset(self) -> None:
        self.consecutive_ms = 0
        self.echo_energy = 0.0
