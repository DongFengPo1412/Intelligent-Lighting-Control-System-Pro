# Local music library

Chinese homophones are matched against the catalog. Larger pronunciation differences require a strong, clearly separated artist/title match; otherwise the user chooses a candidate. Frequent artists provide spelling hints only after waking. This does not establish unrestricted accent/foreign-title recognition. Speaker playback defaults to a 155 Hz high-pass filter, `0.20` linear gain (about −14 dB) and a digital peak ceiling of `0.82`. MIR uses the original PCM and speech has its own gain. Set `KURISU_MUSIC_GAIN` in `(0,5]` and restart to override the default.

The web selector shows the configured gain, including custom values. Changes apply when playback starts, resumes or restarts after a seek. Already processed PCM retains its original gain.

[简体中文](LOCAL_MUSIC.md) · [日本語](LOCAL_MUSIC.ja.md) · [Pro guide](PRO_FEATURES.en.md)

The PC reads the original files, decodes the selected song to 16 kHz mono PCM, and sends it to the board speaker over Wi-Fi by default. USB audio is available for diagnostics. FFT bands, RMS and onsets from the same PCM drive the halo or 16-column spectrum. No SD-card hardware is required; keep the PC running and connected to the board's network.

Open `/#settings` to configure the PC music folder, then use `/#music` to search titles/artists and play a result. The legacy `/pro.html#musicLibrary` redirects to the unified music page. The current search result defines the queue; clear the search to use the full catalog. Previous/next, stop, sequential/shuffle and off/list/single repeat are available. Sequential playback follows the search order at selection time across all pages. Turning off shuffle resumes that order at the current song. Click or drag the progress bar to seek.

Embedded title/artist tags take priority over filenames. Source files are not moved or batch-converted. Only the selected song is decoded. Local playback bypasses the 20 MiB upload limit but retains a 30-minute duration limit and 16 kHz mono output. SoundFile handles available formats; existing PyAV supplies a fallback, whose codec support depends on the installed environment. Not every file/codec has been individually validated.

With the complete voice service, wake first and request a song in Chinese, for example `播放周杰伦的七里香`, an artist collection with `播放艾伦沃克的歌`, or `下一首`, `上一首`, `停止音乐`, `随机播放`, `顺序播放`, `单曲循环`, `列表循环`, `取消循环`. For ambiguous matches, clarify the title or choose by number with `播放第2首` or `播放第 2 首`. Automatic track changes and repeat playback preserve the choices. Starting a requested track or skipping manually clears them. This uses bounded request patterns and catalog matching, not unrestricted language understanding. Use `暂停音乐` or `暂停播放音乐` to pause. Resume from the saved position with `继续播放`, `继续播放音乐` or `恢复播放音乐`. Text chat uses the same router. Playback itself confirms a song request, avoiding overlapping TTS.

Text chat checks intent before interrupting playback. `下一首？`, `暂停一下？`, `暂时不要停止音乐`, `不要暂停播放音乐` and `“停止音乐”` leave playback unchanged. `这是什么歌？` requests the current track and returns text only during playback. Repeating `继续播放`, changing the play order or repeat mode, negating a control (`别暂停音乐`), enclosing a title in double angle brackets (`《晴天》`) or requesting a song that cannot be found leaves the current track playing. Feedback is text only. Ordinary chat can interrupt playback for speech. After acquiring the playback lock, the server stops audio only if the turn is still active and the same playback attempt is current. Once a stop has begun, the server still checks the device acknowledgement. A lighting request preserves the paused position, including after an interrupted transfer. The player retries any outstanding stop acknowledgement before sending more audio. An explicit stop clears the resume point. If a resume or track change is cancelled before audio is committed, the paused track can resume without another upload. The voice router keeps question marks in the transcript after removing the wake word. Voice wake-up retains its separate interruption policy.

A successful library switch clears the old queue, candidates and decoded audio. If the new directory is invalid or cannot be scanned, the previous library and playback state remain available. Invalid seeks leave automatic advance intact. Resuming after a paused seek to the end uses the clamped position. Both manual and automatic skips retain the current music visualization.

The web selector reads `visual_fluid` from the player to show the halo (30) or spectrum (15). It stays locked during pause. The player requests a music mode only after the worker starts. Auto-advance and repeat send no mode command. An active countdown continues even if a phone started it directly or the PC missed the board’s acknowledgement. If the player still controls the display, it checks the current frame on completion or stop. It retries a busy read for up to one second and restores the pet (17) only after confirming a music mode.

A track change replaces the cached audio only after the playback thread starts. If the analysis thread cannot start, the selected track stays paused at its start or seek position. If the end-of-track monitor cannot start, playback continues and the queue reports an error. Automatic advance is unavailable for that play. The playback thread then handles display restoration at the end. If the next file has moved or cannot be decoded, the same restoration rules apply. A manual selection or resumable pause keeps its display.

Chat acknowledges play and resume requests when submitted. An immediate failure appears in the reply. If a later status update reports an error for the same `music_attempt`, the web client adds it to that message. If an automatic track change fails before the next request starts, the client shows a separate notice and preserves the previous track’s result. A successful first write alone does not confirm board playback.

The player requires a complete counter snapshot before sending the first packet. If web polling occupies the status channel, the initial read, Wi-Fi stop check and final USB read retry within their respective time limits. The final USB check retries only `telemetry_busy` and can be cancelled without resending audio. Playback confirmation requires four unsigned 32-bit counters before and after playback. Accounting for wraparound, both received and played sample counts must increase by the number sent, with no new drops or errors.

The firmware rounds positive and negative samples symmetrically during linear interpolation from 16 to 24 kHz. `audio_played` counts input samples. A failed write of the final interpolated frame increments `audio_errors` once for the active stream. Cancelling the stream discards its pending tail.

Update the ESP32-S3 firmware and PC application together. Older firmware can leave failed writes out of the dropped-sample count, preventing the PC from confirming that playback has stopped.

Pausing, stopping, changing tracks, seeking or interrupting music with a wake word first cancels the current stream. For Wi-Fi PCM, the host waits for a TCP marker echo, an `audio_abort` acknowledgement and stable playback counters. Firmware blocks new PCM, waits for in-flight operations and drains the queue. A timeout rejects the stop and blocks new PCM until a successful retry. The host also requires `audio_played + audio_dropped` to equal `audio_rx` modulo 2³². USB audio uses the control acknowledgement. If the board does not confirm the stop, `stop_pending` remains set. The next request must confirm the stop before sending new audio.

If a song starts while speech is waiting for synthesis, a connection or the playback lock, the pending reply is discarded before its first packet. A successful stop retry does not replay it.

If the connection or the first PCM packet fails, pressing Resume again retries from the original pause point. If transmission stops partway through, the player adds the shorter of elapsed playback time and the duration of the audio sent to the starting position. If all data was sent but the board did not confirm playback, the player shows the end position and reports an error without automatically advancing or repeating the track.

During Wi-Fi music, the complete voice service can monitor the wake word. Acoustic KWS and unprompted ASR must both confirm it before cancelling the song and accepting the next command. Lyrics do not directly enter normal command transcription. Reference-audio processing is not a claim of mature acoustic AEC; false/missed wakes still require listening tests across songs, distances and levels. `KURISU_MUSIC_WAKE=0` disables wake detection during music even when `KURISU_BARGE_IN=1`. Web controls remain available. USB playback does not enable this monitor. `--no-audio` disables automatic voice/TTS but retains web music playback.

`KURISU_MUSIC_DIR` optionally overrides the saved folder. The saved folder is in `KURISU_DATA_DIR/music-library.json`; tag cache is in `KURISU_CACHE_DIR/music-library-tags.json`, checked against size and modification time. Personal music paths, songs, generated audio and runtime files do not belong in Git.

API:

- `GET /api/pro/library?q=...&offset=0&limit=30`: paginated catalog, maximum 100 entries per page.
- `POST /api/pro/library`: `{"action":"configure","root":"absolute path"}` or `{"action":"scan"}`.
- `POST /api/pro/music`: `{"track_id":"catalog ID","visual":"fluid","scope":"query"}`; optional `single:true`. A `query` field instead resolves a song request and explains ambiguity.
- Music actions: `next`, `previous`, `pause`, `resume`, `stop`, or `options` with `order:sequential|shuffle` and `repeat:off|one|all`. Use `{"action":"seek","position":30}` to jump to 30 seconds.
- `POST /api/pro/music-upload?visual=fluid` accepts raw audio bytes. Starting an uploaded track clears the library queue.
- `GET /api/pro/status`: current track, queue position, duration/progress, errors, library status, dispatch statistics and `voice_wake`.

Only catalog IDs resolve to local files, with a containment check on playback. Missing files, failed decoding and unacknowledged commands are not reported as successful playback. Stop/switch invalidates the prior automatic queue continuation.

Offline tests: `tests/test_music_library.py`, `tests/test_music_follow.py`, `scripts/test_interaction_regressions.py`. Use a task cache for fixtures/logs. Physical acceptance is separate; see [board records](hardware-checks-20261023.en.md).
