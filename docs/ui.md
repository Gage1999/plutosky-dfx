# Browser UI

Structure, build and test of the single-page UI the device service serves.

## Status

Working on the board: a status page, the radio form, the static spectrum with
its settings, the decoder card, the recorder, stream start and stop, the
loaded module's parameters, and the FM card that plays `fm-v1`'s audio.
A click on the spectrum tunes, and frequencies have step buttons.  See
"Layout" and "Tuning".

## Layout

| Area | Holds |
|---|---|
| App bar, top | loaded decoder, center and rate, and the state badge; stays at the top while the page scrolls |
| Main column | the spectrum card.  In a window at least 1100 by 780 pixels it stays in view while the controls scroll, and fills the window's height |
| Control column, right | Decoder, FM radio, Radio, Raw signal recorder, Decoder settings, in that order |
| Diagnostics, bottom | three columns, Stream, FM audio and IQ recording, Spectrum and Counters, System, in a section that starts closed; below 1100 pixels two, with System across the bottom, and below 760 one.  Whether it is open is kept in the browser |

Below 1100 pixels wide the control column follows the spectrum.  Below
600 pixels labels sit above their controls.

- A field's range and default show while it is being edited, over the
  rows below so nothing moves, and under it once refused
- The recorder's hints are shown in its empty fields
- The spectrum's settings are above the plot and the waterfall's below it
- The cards show what a user acts on; exact readings, averaging and the
  audio player's state are in Diagnostics
- A live number changes at most twice a second (`setReading` in
  `src/dom.ts`), so it can be read; bars and plots move with every frame.
  Words, such as the squelch state, and a newly pointed bin show at once
- Clicking the title of Radio, Raw signal recorder or Decoder settings folds the card.
  The last two start folded; the choice is kept in the browser.  A running
  recording unfolds the recorder
- The Radio card names the settings beyond the chip's rated range in a line
  under the form
- Tooltips explain the settings, meters and main diagnostics, on hover or when
  a button or list is reached with the keyboard.  All texts are in one list
  in `src/help.ts`, each with the selector it belongs to, and at most 70
  characters long
- Errors, warnings and notes are one short sentence: what happened, and what to
  do where there is something to do.  Exact numbers and causes are in
  Diagnostics
- Frequencies are tuned from the spectrum or stepped at their fields, see
  "Tuning"

## Tuning

A click on the spectrum line or the waterfall tunes:

| Loaded | A click | Snapped to |
|---|---|---|
| `fm-v1` | tunes the station, as Tune does | the nearest station, 200 kHz apart on odd tenths of a MHz as in the Americas, within the station's range in the profile |
| any other module | centers the radio there, as Apply does with only the center | a round step near 1/256 of the sample rate: 1, 2 or 5 times a power of ten, 100 kHz at 30.72 MSPS |

- The pointer reading above the plot says what a click will do, such as
  "Click to tune 101.2 MHz", and the pointer is a crosshair.  Where a click
  would do nothing neither shows: outside the FM band, while the card's
  request waits, and for the center while a recording holds the radio.
  A center picked during a switch is applied when it ends, as [`api.md`](api.md)
  says for `PUT /api/v1/radio`
- While `fm-v1` is loaded the station is marked on the plot with a line
  and its frequency, and the mark follows each tune

The radio's center and the FM station have a step button on each side:

| Field | Step | With Shift |
|---|---|---|
| Center frequency | 1 MHz | 10 MHz |
| Station | 200 kHz, to the next station | 1 MHz |

- The arrow keys step a focused field too, and so does the wheel, but only
  while the field has focus: a wheel turned to scroll the page does not
  retune
- A step lands on the step's grid: up from 102.4 MHz is 103 MHz
- The value is sent 500 ms after the last step, so a run of steps sends
  one request.  A step made while a request waits is sent after its reply
- Enter in the station field tunes
- A step on the station while the stream is stopped stays in the field and
  is not sent, as Tune is off then

## What the page shows

| Card | Contents | Source |
|---|---|---|
| App bar | loaded module, center and rate, and one badge: Connected while all is well, else the link's state, or the DFX state in words (Stopped, Switching with the stage, Degraded) | WebSocket events |
| FM radio | while `fm-v1` is loaded: Play and Stop, volume, Record with the length and size so far, the station with presets, Reduce interference, the signal strength, modulation and loudness meters, and the squelch state while a squelch is set | audio frames (type 1, `AUDIO_S32`) with their readouts, `module.readouts` in status; `PUT /api/v1/mode/parameters`, `POST /api/v1/mode/park` |
| Spectrum | the static spectrum, whatever module is loaded: its settings, the newest row as two lines, average and peak, and a waterfall of either | binary frames of type 2, `spectrum_epoch` and `spectrum_end` events, `spectrum` in status; `PUT /api/v1/spectrum` |
| Decoder | the profiles offered, a switch request, the progress of a switch | `GET /api/v1/profiles`, `POST /api/v1/mode`, `transition` events |
| Raw signal recorder | start, with an optional file name, length and note, and stop; the time and size recorded, and how it ended | `POST` and `DELETE /api/v1/captures`, the data and metadata downloads, `capture` events and `capture` in status |
| Radio | five of the receive settings as a form, limits, lasting warnings | `radio` and `capabilities` in status; `PUT /api/v1/radio` |
| Decoder settings | the loaded module's parameters as a form | `PUT /api/v1/mode/parameters` |
| FM audio | while `fm-v1` is loaded: the exact meter readings, frequency offset, underruns, the audio queued, playback rate and audio dropped | as for FM radio |
| IQ recording | once there is a recording: its file, tuning, samples, bytes sent, buffer, end and losses, and its metadata | as for Raw signal recorder |
| Spectrum, under Diagnostics | the FFTs per row, the share of the signal used, the row rate and the eight counters of the static spectrum | `spectrum` in status |
| Stream | start and stop, what this page received | `PUT /api/v1/stream`, binary frames |
| Counters | the twelve counters of the status reply (SVC-08) | `status` events |
| System | module, reconfiguration, firmware and service fields (SVC-07) | `hello` and status replies |

A banner is shown when `service.backend` is `mock`.

A red banner is shown while the latest switch is a failed one.  It has one
short line for the user:

| After the failed switch | Line |
|---|---|
| a module was restored | "The switch failed. FM broadcast is running.", with the name of what runs |
| nothing was restored (`DEGRADED`) | "No decoder could be loaded. Choose one to try again, or restart the board." |
| the default module's files cannot be used at the start, others can (`not_loadable`) | "No decoder could be loaded. Choose another one, or write the board's SD card again." |
| the board has no module it can use | "No decoder could be loaded. Restart the board, or write its SD card again."  The decoder card shows no list |

Its Details, closed until clicked, give `dfx.last_error`: the module asked for,
the failing stage, the reason and the kernel log reference (UI-06).  The banner
goes away after the next successful switch.

A second red banner is shown while `spectrum.state` is `FAILED`, with
`spectrum.error`: the spectrum could not be proven at service start and
stays off until the service restarts.

## Behavior

- All state comes from the WebSocket: `hello` on connect, then `status` once
  a second.  The page sends no periodic requests while the socket is open
- After a successful request, an `epoch`, a `stream_end`, a
  `spectrum_epoch` or a `spectrum_end`, the page reads
  `GET /api/v1/status` once, since those change fields the `status` event
  does not carry (module parameters, the gain range)
- If the socket closes the page retries it after 1 s, doubling to 5 s, and
  meanwhile reads status every 2 s.  The badge then says
  "Reconnecting".
  This is also what a fifth page sees: the service allows four sockets
- A form field follows the device value until it is edited.  An edited field
  is highlighted and keeps its text while live values keep arriving
- Apply sends only the edited fields.  Revert drops the edits
- The page checks only that a number is a number.  Ranges are checked by the
  service, whose limits come from the driver; its error is shown at the
  field the reply names
- After a radio change the form shows the read-back.  When that differs from
  the request, or the service moved another setting to fit it (the gain, the
  RF bandwidth, the center), a note says so
- The gain field is editable only in `manual` gain mode; in the automatic
  modes it shows the gain the chip has chosen
- The antenna port is not on the page: this board wires one, so there is
  nothing to choose.  The API still has `rf_port`

Units on the page:

| Setting | Shown as | Sent as |
|---|---|---|
| Center frequency | MHz, up to six decimals; a read-back within 5 Hz of a whole kHz, the tuner's step, is shown as that kHz | integer Hz |
| Sample rate | MSPS, up to six decimals | integer samples per second |
| RF bandwidth | MHz, up to six decimals | integer Hz |
| Gain | dB | dB |

## Module parameters

The parameter form is generated from the loaded profile's `parameters` list
in `GET /api/v1/profiles`: a text box for `integer` and `number`, a checkbox
for `boolean`, a select for `enum`, its values written out: `75us` as 75 microseconds.  A new module needs no form code.

An `integer` parameter whose name ends in `_log2` is shown as a list of the
real numbers: `fft_log2` 8 to 12 becomes the choices 256 to 4096.  The
request still carries the log2 value.  A trailing ", log2" is dropped from
the title.

- A parameter in Hz is shown and typed in MHz, as on the radio card, and
  sent in Hz
- A `number` that `accepts_off` takes the word off in place of a number
- A required parameter's hint says "required" in place of a default
- A change of `live` parameters makes no new epoch.  Any other change on a
  running stream restarts it, and the card says so
- The rules are in `src/parameters.ts`, shared with the decoder card

## Decoder card

The list holds the profiles of `GET /api/v1/profiles` whose `offered` is
true; one that is not `loadable` is shown disabled.  `null-v1` is listed as
"No decoder".  A module kept for tests (`offered` false, such as
`spectrum-v1`) is listed only while it is loaded, disabled and marked as a
test module, so the list can show what runs.  The list follows the loaded
module until another entry is chosen.

- Switch sends `POST /api/v1/mode` with the profile name and the profile's
  required parameters, so the module starts with defaults for the rest.
  Choosing the loaded module reloads it
- A required parameter, such as `fm-v1`'s station, is a field under the
  list while another module than the loaded one is chosen.  It is filled
  in with the last value this browser used for that profile, kept in local
  storage.  A reload gives the values in use, and its button is plain
- The `PARK` stage of an `fm-v1` load reads "moving the center to a quiet
  spot"
- During a switch the card names the stage in plain words and its controls
  are off, as is the stream button (UI-05).  The header badge shows the
  same state.  The spectrum keeps running through it
- A request the service refuses is reported in the card.  A switch that
  fails later is reported by the red banner

## FM card

Shown while `fm-v1` is loaded (`src/fm.ts`); the service side is in
[`fm-v1.md`](fm-v1.md#service-and-browser), "Service and browser".

- Play starts the sound; browsers refuse it before a click.  Stop ends it,
  and the frames still arrive and feed the meters
- Play stays on while a switch runs and while the link is down, so the sound
  goes on by itself when `fm-v1` comes back after a service restart.  It ends
  when another module runs
- Volume scales the sound after the level meter; it is kept in local
  storage
- "Record audio" saves the decoder's audio as a WAV file, see
  [Recording the sound](#recording-the-sound)
- Station: typed in MHz and sent by Tune or Enter, a live change with no
  new epoch.  It can also be stepped or picked on the spectrum, see
  "Tuning".  The station is also remembered for the next load
- "Previous station" and "Next station" tune to the nearest station received
  below or above, and go round at the end of the band.  Received is what the
  spectrum labels: a channel 12 dB over the floor and stronger than those beside
  it.  Only stations inside the received span count, so a narrow sample rate
  leaves few; with none the card says so
- Presets: "Save as preset" asks for a name, which may stay empty, and keeps the
  station in local storage.  The button shows the frequency and the name, or the
  name alone when that has the frequency in it; it tunes there, its x removes it.
  While the station is a preset the button is "Rename preset".  The names are kept
  apart from the stations, so a page without names still reads the list
- Reduce interference sends `POST /api/v1/mode/park` and says where the center went
- A new stream epoch, a stream end or a new connection empties the queue

The FM radio card shows the first three in whole units, the level as its
peak, and the squelch while one is set; the FM audio card under Diagnostics
shows the exact readings.  Meters, each shown when the audio it describes plays, from the play time
the player gives each frame; while stopped, when the frame arrives:

| Row | Source |
|---|---|
| Signal strength | the frame's channel power, dBFS |
| Modulation | the frame's peak swing, kHz and the share of 75 kHz |
| Loudness | the samples as received, after the service's mute, before the volume: RMS over the last 300 ms and the highest peak of the last second, dBFS |
| Squelch | off, open, or closed (muted, or played under it with `monitor`), from the frame's flag bits; "retuning" while `SETTLING` |
| Frequency offset | `module.readouts.frequency_offset_hz` and the span it averages |
| Underruns since Play | counted from 1 s after Play (NBFM-03) |
| Audio queued | the audio ahead of the speaker when the latest frame came, and the target |
| Playback rate | the play rate's deviation |
| Audio dropped | the audio dropped since Play |

The player (`src/player.ts`) is the only part that touches Web Audio,
so an AudioWorklet could replace it:

| Part | Design |
|---|---|
| Output | an `AudioContext` at 48 kHz; each frame one buffer, scheduled to start where the one before ends |
| Queue target | 100 ms; 40 ms more after each underrun, up to 200 ms; after 30 s with none, 10 ms less every 10 s back to 100 ms |
| Steering | the page resamples each frame so the queue moves toward its target: within 0.1 %, the whole 0.1 % at 50 ms off target |
| Resampler | 32-tap windowed sinc (Blackman, cut at 0.9 of Nyquist), 512 phases with the two nearest blended: flat past 15 kHz |
| Underrun | a frame that comes with less than 5 ms queued: the queue starts again at the target, with a 5 ms fade in |
| Backlog | a queue more than 150 ms over its target, after the audio clock stalled or frames held up by the network came at once: it is dropped and starts again at the target.  What is playing fades out over 5 ms, 50 ms ahead of the clock, since the browser renders ahead of it.  Not counted as an underrun; the audio dropped is shown |
| Fades | each frame moves a 5 ms fade to 0 at the end of the queued audio, so a gap starts with a fade, not a click |

### Recording the sound

"Record audio" opens a window for a file name and a length in minutes, both
optional.  The page then collects the audio frames (`src/wav.ts`), and "Stop
recording" or the end of the length saves them through the browser's downloads
(NBFM-04).  The board does nothing
for it.  Raw IQ is recorded by another card, see
[Recorder card](#recorder-card).

| Item | Behavior |
|---|---|
| File | WAV, 48 kHz, mono, 16 bit: 5.8 MB per minute.  The module sends 24 bit; the lower 8 are left out |
| Name | asked for before the start.  Left empty: `plutosky-<UTC time>-<station>-fm.wav`, with the time and station at the start.  Characters a file system refuses become `-` |
| Source | the frames as they arrive, before the player: the volume, underruns and dropped audio do not change the file, and Play can be off |
| Lost frames | filled with silence of the same length, found by the sequence number, also over a lost connection.  The card says how much |
| New stream epoch | the file goes on without a gap, since the time missed is not known, and the card says so |
| End | "Stop recording", the length typed, another decoder, or 4 hours (1.4 GB), the longest length taken: the browser holds the file until it is saved |
| Leaving the page | the browser asks first; the recording is lost if the user leaves |

## Recorder card

The recorder is in `src/recorder.ts`; the API and the file format are in
[`recorder.md`](recorder.md).  The card is titled "Raw signal recorder" and its
button "Record raw signal", so it is not taken for "Record audio" on the FM
card, which saves the sound ([Recording the sound](#recording-the-sound)).

- "Record raw signal" opens a window for a file name, a length and a note, all
  optional.  The name is asked before the recording, since the browser names the
  file when the download begins.  Cancel or Escape records nothing
- "Start recording" sends `POST /api/v1/captures` with the laptop's clock as
  `client_time`, the length in seconds times the radio's sample rate as
  `max_samples`, the note as `description` and the name as `file_name`.
  Characters the service refuses in a name become `-`.  The page then
  starts the data download as a link click, so the browser's own download
  manager saves the file as it arrives.  Starting that download starts the
  recording
- When a recording this page started is done, the page saves its metadata
  by itself.  A "Save metadata" link for the latest recording is in the
  diagnostics, for a reload or a browser that blocked the second download:
  Chrome asks once per site before a download no click started
- During a recording the same button is "Stop recording".  It sends `DELETE`:
  the capture ends with the block being filled, and the rest of the buffer is
  still sent, with the button off meanwhile.  It stops a recording of another
  page too
- The card speaks only of recordings this page started.  How an earlier one or
  one of another page ended is in the diagnostics
- The radio card's Apply is off during a recording, with a note: the service
  refuses radio changes while a recording holds the radio
- The card shows the time and size recorded.  Once a tenth of the buffer is in
  use and it is filling, it also says when the recording will end by itself
- The exact progress is the "IQ recording" card in the diagnostics, from the
  `capture` object of the status and `capture` events, once a second: file
  name, tuning, elapsed time on this page, signal captured in seconds and
  samples, bytes sent and the send rate, the buffer in use in MiB, when the
  buffer will fill, how it ended, and the samples lost with the cause.  Bytes
  sent are those the board handed to the network; it cannot know what the browser
  kept
- The send rate is measured over the last 3 s of updates.  "Buffer full
  in" is the free buffer over the difference between the radio's data rate
  and that send rate; "not filling" when the radio is no more than 5 %
  faster than the link
- When the recording is done the card says how long and how large the file is,
  or why it ended early: green for a stop or its length, amber for a full
  buffer, red for lost samples, an interrupted download, no download, or a fault
- The window states the data rate to save, 4 bytes per sample.  When the link is
  known to be slower, and the buffer would fill before the typed length or none is
  typed, it says after how long the recording would end.  A box then offers the
  highest sample rate that fits; ticked, it is set at "Start recording"
- Once a recording at the rate offered is done, or did not start, the page gives the
  radio its sample rate, RF bandwidth and center from before, and the card says
  "Back to 30.72 MSPS."  With a station tuned to meanwhile that the old center cannot
  reach, the center stays near the station.  Nothing is put back when the rate was
  changed since, or when the page was closed or reloaded during the recording

| Value | Worked out as |
|---|---|
| Link rate | the highest send rate of a recording that used a tenth of the buffer or more; a faster one raises it.  A recording the link keeps up with sends only what the radio makes, so it does not count.  Kept in local storage; until it is known nothing is said, as no link speed is built in (NET-08) |
| End | 90 % of the buffer over the data rate less the link rate: a recording ends with about a tenth of the buffer free |
| Rate offered | 90 % of the link rate, plus 80 % of the buffer over the length when there is one; down to a multiple of 480 kHz, which `fm-v1` needs |

## Spectrum view

Drawn on two plain canvases by `src/spectrum.ts`, with no plotting library.  It
shows the static spectrum ([`static-spectrum.md`](static-spectrum.md)), which
runs beside whatever module is loaded, so it is on the page at all times and
goes on through a decoder switch.

Settings, applied as soon as one is chosen:

| Control | Choices | Sent as |
|---|---|---|
| FFT size | the sizes of the schema's `fft_log2`, each with its bin width at the radio's sample rate: "1024 points, 30 kHz bins" | `fft_log2` |
| Row time | 50, 100, 200, 500 and 1000 ms, and the value in use when it is another | `row_period_us` |

- Every change sends `avg_auto` true as well: the service chooses the FFTs per
  row, the most that fit in the row time, so rows come on time
  ([`api.md`](api.md#put-apiv1spectrum), `PUT /api/v1/spectrum`).  "Averaging",
  under Diagnostics, shows the count in use: `avg_count`, or 2^`avg_log2` while
  it is 0.  Averaging fixed through the API is shown as fixed, and the next
  change on the page makes it automatic again
- While the request runs both lists are off.  A refused request is
  reported under them and the lists go back to the values in use

"Signal used" is measured from `spectrum.counters` of the status events,
over the readings of the current spectrum epoch in the last 5.5 s: the
change in `samples_used` over the change in `input_samples`, and the rows
per second as the change in `output_frames` over the input samples divided
by the sample rate.  Timing by the input samples keeps the browser's timer
out of it.  Readings repeated during a switch are not used.  It reads
"measuring" until the readings span 1.5 s of input.

| Part | Rule |
|---|---|
| Vertical scale | fixed, -120 to 0 dBFS, grid every 20 dB; no auto-ranging |
| dBFS | (value - 11263) x 3.0103 / 256, the scale of `SPEC_AVG_PEAK_U16` in [`spectrum-v1.md`](spectrum-v1.md) |
| Frequency axis | RF frequency in MHz, from the `spectrum_epoch` event: center minus half the sample rate on the left, plus half on the right.  While `fm-v1` is loaded only 88 to 108 MHz is shown, or the part of it the radio receives; the range comes from the profile's `station_hz`.  The axis then has a mark at every station frequency, 200 kHz apart from 88.1 MHz, and a label at every one, or every 1, 2 or 5 MHz, as fits the width; the canvas attribute `data-labels` lists them.  The strongest bin and the color fit then use only the bins shown |
| Bin order | the payload holds N average values, then N peak values; in each, the two halves are swapped, so the center frequency is in the middle |
| Line | the newest row: the average as a thick trace in the accent color, the peak as a thin one in the peak color behind it.  With more bins than pixels each pixel column shows its strongest bin |
| Station labels | while `fm-v1` is loaded, over the peak of each station received: a channel whose average is 12 dB over the floor, until it falls under 8 dB, and stronger than the channels beside it, which a strong station's sidebands fill.  Levels are smoothed over 1.5 s and the labels renewed once a second.  Where two would overlap the stronger is kept; the tuned station has its own mark.  The canvas attribute `data-stations` lists them |
| Waterfall | one canvas column per bin, stretched to the plot width; newest row at the top.  One row per pixel of its height: where the card fills the window, as many rows as fit, 64 to 1200; elsewhere 256.  A new height keeps the newest rows that fit and repaints them |
| Waterfall source | "Waterfall shows": the peak at first, or the average.  The peak shows a short burst at its full level; the average shows how often a signal is there.  A change repaints the rows already shown from the kept values of the other kind and fits the colors again; the canvas attribute `data-source` names the one shown |
| Waterfall color | dark blue for the weakest level through blue, green, yellow and orange to dark red for the strongest, in eleven evenly spaced steps blended between; the same in the light and dark page themes |
| Waterfall color range | the levels of the weakest and strongest color, shown in two fields under the waterfall.  A fit puts the weakest color at the noise floor and the strongest a span above it, 50 dB at first.  A level outside the range takes the color of the nearer end.  The line plot's scale does not change |
| Readouts | above the plot, the frequency in large type: the strongest bin of the peak with its level, named by the nearest station while `fm-v1` is loaded; and the bin under the pointer with its levels, its label saying what a click does.  Levels in whole dB |

Buttons beside the card's title:

| Button | Does |
|---|---|
| Max hold | adds a thin line, magenta, with the highest peak of each bin since it was turned on, and its level to the pointer reading.  "Clear" starts it again.  It also starts again by itself when the center, sample rate or FFT size changes, as its bins no longer match; a new row time or gain leaves it |
| Pause | keeps the line, waterfall, labels and held levels as they are, through a retune or a new decoder too, while the radio and the sound go on.  Colors and "Waterfall shows" still work on the paused picture.  "Resume" shows what arrives now, with the rows that came meanwhile; Max hold and Clear are off until then |
| Save picture | asks for a file name and saves what is shown as a PNG: the center, the sample rate, the time of the newest row in UTC, a key, the lines, the waterfall with the tuned station marked, and the color scale.  The picture is taken when the button is pressed.  Left empty, the name is `plutosky-<UTC time>-<center>-spectrum.png` |

- The line and the waterfall are cleared at every `spectrum_epoch` event,
  so rows of two FFT sizes or two tunings never share a picture (UI-05).
  The service starts one for a new setting, a sample-rate change and a
  center-frequency change.  A module's `epoch` event leaves them alone
- After a `spectrum_end` the picture stays as it was until the next
  `spectrum_epoch`, and the card says the spectrum is stopped
- A row whose header `epoch` is not the current spectrum epoch is not drawn
- The color range is fitted to the noise floor when a spectrum epoch starts
  (a new center, sample rate, FFT size or row time), when the page loads or
  reconnects, when the waterfall source or the band shown changes, and with "Fit to noise
  floor".  Between those it stays, so a change in level shows as a change
  in color
- A fit takes the floor as the middle level (the median) of the newest row;
  signals that fill less than half the band do not move it.  The weakest
  color goes to that level in whole decibels and the span is kept.  The
  strongest color stops at 0 dBFS, so a wide span is cut short there
- The two levels can be typed at any time, which also sets the span
- A new color range applies as it is typed and repaints the rows already
  shown.  The repaint is spread over animation frames, about 6 ms in each,
  newest rows first, so a new range does not stall the page; the canvas
  attribute `data-stale` counts the rows still to be repainted.  Both levels must be within -120 to 0 dBFS and at least 1 dB
  apart; otherwise a message is shown and the range in use stays
- The span of the color range and the waterfall source are kept in the browser's local
  storage, so they are per browser and survive a reload.  Nothing about them is sent to the service

## Received frames

The stream card counts the module's binary frames (type 1) this page
receives in the current stream epoch.  The spectrum's rows (type 2) are not
counted there.

| Row | Meaning |
|---|---|
| Frames received, frames per second | frames of the current epoch |
| Last sequence number | `sequence` of the newest frame |
| Sequence numbers skipped | gaps in `sequence`; expected when the service rate-limits |
| Frames marked rate limited | frames with `RATE_LIMITED` set |
| Frames marked dropped before | frames with `CLIENT_DROPPED` set |
| Old-epoch frames discarded | frames whose header `epoch` is not the latest `epoch` event's |
| Wrong test patterns | `TEST_U64` frames where a payload word is not `(sequence << 32) or k`; "not checked" for other formats |

A header longer than 32 bytes, as `fm-v1`'s 40, is read: the payload
starts at `header_bytes`.

The counts start again at every `epoch` event (UI-05).

## Source layout

Everything is in `sw/ui/`.  There is no framework and no runtime package:
the bundle is the project's own code only, with no fonts or scripts from the
internet.

| File | Role |
|---|---|
| `index.html` | the page shell |
| `src/main.ts` | builds the page, handles WebSocket events, polls when the socket is closed |
| `src/types.ts` | the API's JSON shapes as TypeScript types |
| `src/api.ts` | HTTP requests; all paths are relative |
| `src/socket.ts` | the WebSocket, reconnection, binary frame header parsing |
| `src/state.ts` | the shared state and the redraw queue |
| `src/frames.ts` | per-epoch frame counts and the `TEST_U64` payload check |
| `src/fm.ts`, `src/player.ts`, `src/wav.ts` | the FM card and its meters; the audio player; the WAV file of a recording |
| `src/parameters.ts`, `src/remember.ts` | how a parameter is shown and read in a form; the values kept for the next load |
| `src/help.ts` | the tooltips and their texts |
| `src/field.ts` | one form control that follows a live value until edited |
| `src/radio.ts`, `src/settings.ts`, `src/stream.ts`, `src/status.ts` | the radio, decoder settings, stream and status cards |
| `src/spectrum.ts` | the spectrum card: settings, share used, the line and the waterfall, the station mark and the click that tunes |
| `src/stepper.ts` | the step buttons, arrow keys and wheel on a frequency field |
| `src/mode.ts` | the decoder card |
| `src/recorder.ts` | the recorder card |
| `src/dom.ts`, `src/format.ts`, `src/style.css` | element helpers, text formatting, styles |
| `test/ui-test.mjs` | the browser test |
| `vite.config.ts` | bundle output and the development proxy |

## Build

Needs Node.js 22 and npm on the build host.  The board receives static files
only.

| Command | Result |
|---|---|
| `make ui` | installs the pinned packages, type-checks, bundles into `build/ui/` |
| `make deploy` | builds the UI and installs it on the board with the service |
| `make svc-mock` | runs the host service with the fake hardware layer on `SVC_PORT`, serving `build/ui/` |
| `make ui-dev` | runs the Vite dev server on `127.0.0.1:5173`, proxying `/api` and `/ws` to the mock |
| `make ui-dev UI_BACKEND=board` | the same, proxying to the service `make deploy` started |

Build-time packages are pinned with exact versions and integrity hashes in
`sw/ui/package-lock.json`; `make ui` installs them with `npm ci`.

## Environments

The same `build/ui/` bundle runs in all three (UI-02).  It uses relative
paths only and takes the WebSocket address from the page's own address.

| Environment | Page served by | API answered by |
|---|---|---|
| Deployed | the service on the board | the board |
| Development | `make ui-dev UI_BACKEND=board` on the build host | the board, through the proxy |
| Offline development | `make svc-mock`, or `make ui-dev` | the mock on the build host |

The dev server listens on the build host's loopback only (NET-05).  To reach
it from another machine, forward the port over SSH (NET-04), then open
`http://localhost:5173`:

    ssh -L 5173:127.0.0.1:5173 <build-host>

A request with a `Host` other than `localhost` is refused by the dev server
unless that name is in `PLUTOSKY_ALLOWED_HOSTS`, a comma-separated list.

`PLUTOSKY_UI_PORT` changes the dev server port.

## Test

`make ui-test` loads the built page in headless Chromium against the mock and
compares what it shows with the API; see [`verification.md`](verification.md).

| Command | Tests |
|---|---|
| `make ui-test` | the bundle served by a mock it starts itself |
| `make ui-test URL=<base-url>` | a service or dev server already running |
| `make ui-board-test` | the bundle served by the board |

The test needs a headless Chromium once per machine:

    cd sw/ui && npx playwright-core install chromium-headless-shell
