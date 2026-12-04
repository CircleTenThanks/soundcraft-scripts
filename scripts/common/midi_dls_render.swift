import AVFoundation
import AudioToolbox
import Foundation

// Usage: midi_dls_render <notes_tsv_path> <output.wav> <total_sec> [sample_rate] [soundbank_path]
// notes_tsv_path lines: start_sec\tend_sec\tpitch\tvelocity
guard CommandLine.arguments.count >= 4 else {
    fputs("Usage: midi_dls_render <notes_tsv> <output.wav> <total_sec> [sample_rate] [soundbank_path]\n", stderr)
    exit(2)
}

let tsvURL = URL(fileURLWithPath: CommandLine.arguments[1])
let outURL = URL(fileURLWithPath: CommandLine.arguments[2])
let totalSec = max(0.5, Double(CommandLine.arguments[3]) ?? 1.0)
let sampleRate = CommandLine.arguments.count >= 5 ? (Double(CommandLine.arguments[4]) ?? 44100.0) : 44100.0
let defaultDls = "/System/Library/Components/CoreAudio.component/Contents/Resources/gs_instruments.dls"
let soundbankPath = CommandLine.arguments.count >= 6 ? CommandLine.arguments[5] : defaultDls
let soundbankURL = URL(fileURLWithPath: soundbankPath)

struct NoteEvent {
    let frame: AVAudioFramePosition
    let isOn: Bool
    let pitch: UInt8
    let velocity: UInt8
}

do {
    let tsvText = try String(contentsOf: tsvURL, encoding: .utf8)
    var events: [NoteEvent] = []
    for rawLine in tsvText.split(separator: "\n") {
        let cols = rawLine.split(separator: "\t")
        if cols.count < 4 { continue }
        guard let sSec = Double(cols[0]), let eSec = Double(cols[1]),
              let pitchInt = Int(cols[2]), let velInt = Int(cols[3]) else { continue }
        let pitch = UInt8(max(0, min(127, pitchInt)))
        let vel = UInt8(max(1, min(127, velInt)))
        let sFrame = max(0, AVAudioFramePosition(llround(sSec * sampleRate)))
        let eFrame = max(sFrame + 1, AVAudioFramePosition(llround(eSec * sampleRate)))
        events.append(NoteEvent(frame: sFrame, isOn: true, pitch: pitch, velocity: vel))
        events.append(NoteEvent(frame: eFrame, isOn: false, pitch: pitch, velocity: 0))
    }
    events.sort { a, b in
        if a.frame != b.frame { return a.frame < b.frame }
        return (!a.isOn && b.isOn) // note-off before note-on at same frame
    }

    let engine = AVAudioEngine()
    let sampler = AVAudioUnitSampler()
    engine.attach(sampler)
    guard let format = AVAudioFormat(standardFormatWithSampleRate: sampleRate, channels: 2) else {
        throw NSError(domain: "midi_dls_render", code: 1, userInfo: [NSLocalizedDescriptionKey: "Invalid format"])
    }
    try engine.enableManualRenderingMode(.offline, format: format, maximumFrameCount: 4096)
    engine.connect(sampler, to: engine.mainMixerNode, format: format)
    try engine.start()

    try sampler.loadSoundBankInstrument(
        at: soundbankURL,
        program: 0,
        bankMSB: UInt8(kAUSampler_DefaultMelodicBankMSB),
        bankLSB: UInt8(kAUSampler_DefaultBankLSB)
    )

    try FileManager.default.createDirectory(
        at: outURL.deletingLastPathComponent(),
        withIntermediateDirectories: true
    )
    try? FileManager.default.removeItem(at: outURL)
    var outSettings = engine.manualRenderingFormat.settings
    outSettings[AVLinearPCMIsNonInterleaved] = false
    let outFile = try AVAudioFile(
        forWriting: outURL,
        settings: outSettings
    )
    guard let buffer = AVAudioPCMBuffer(pcmFormat: engine.manualRenderingFormat, frameCapacity: 4096) else {
        throw NSError(domain: "midi_dls_render", code: 2, userInfo: [NSLocalizedDescriptionKey: "Buffer alloc failed"])
    }

    let totalFrames = AVAudioFramePosition(ceil(totalSec * sampleRate))
    var renderedFrames: AVAudioFramePosition = 0
    var evIdx = 0
    let blockSize: AVAudioFramePosition = 256

    while renderedFrames < totalFrames {
        while evIdx < events.count && events[evIdx].frame <= renderedFrames {
            let ev = events[evIdx]
            if ev.isOn {
                sampler.startNote(ev.pitch, withVelocity: ev.velocity, onChannel: 0)
            } else {
                sampler.stopNote(ev.pitch, onChannel: 0)
            }
            evIdx += 1
        }
        let nextEvFrame = evIdx < events.count ? events[evIdx].frame : totalFrames
        let step = min(blockSize, min(totalFrames - renderedFrames, max(1, nextEvFrame - renderedFrames)))
        let status = try engine.renderOffline(AVAudioFrameCount(step), to: buffer)
        switch status {
        case .success:
            try outFile.write(from: buffer)
            renderedFrames += AVAudioFramePosition(buffer.frameLength)
        case .insufficientDataFromInputNode, .cannotDoInCurrentContext:
            break
        case .error:
            throw NSError(domain: "midi_dls_render", code: 3, userInfo: [NSLocalizedDescriptionKey: "Render failed"])
        @unknown default:
            break
        }
    }
    engine.stop()
} catch {
    fputs("midi_dls_render error: \(error)\n", stderr)
    exit(1)
}
