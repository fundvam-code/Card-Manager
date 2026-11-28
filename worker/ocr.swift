import Foundation
import ImageIO
import Vision

let recognition = VNRecognizeTextRequest()
recognition.recognitionLevel = .accurate
recognition.usesLanguageCorrection = true
if #available(macOS 13.0, *) {
    recognition.revision = VNRecognizeTextRequestRevision3
}
if let available = try? recognition.supportedRecognitionLanguages() {
    let languages = ["ru-RU", "en-US"].filter { available.contains($0) }
    if !languages.isEmpty {
        recognition.recognitionLanguages = languages
    }
}

if CommandLine.arguments.count == 2 && CommandLine.arguments[1] == "--languages" {
    print(try recognition.supportedRecognitionLanguages().joined(separator: ","))
    exit(0)
}

guard CommandLine.arguments.count == 2 else {
    FileHandle.standardError.write(Data("Usage: ocr IMAGE\n".utf8))
    exit(2)
}

let url = URL(fileURLWithPath: CommandLine.arguments[1])
let source = CGImageSourceCreateWithURL(url as CFURL, nil)
let properties = source.flatMap { CGImageSourceCopyPropertiesAtIndex($0, 0, nil) } as? [String: Any]
let orientation = (properties?[kCGImagePropertyOrientation as String] as? UInt32)
    .flatMap(CGImagePropertyOrientation.init(rawValue:)) ?? .up
let barcode = VNDetectBarcodesRequest()
let handler = VNImageRequestHandler(url: url, orientation: orientation, options: [:])
try handler.perform([recognition, barcode])

let lines = (recognition.results ?? []).compactMap { $0.topCandidates(1).first?.string }
let barcodes = (barcode.results ?? []).compactMap { $0.payloadStringValue }
let result = ["lines": lines, "barcodes": Array(Set(barcodes)).sorted()]
let data = try JSONSerialization.data(withJSONObject: result)
FileHandle.standardOutput.write(data)
