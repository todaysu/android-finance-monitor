import AppKit
import Foundation
import Vision

let args = CommandLine.arguments
let isFast = args.contains("--fast")
let positional = args.dropFirst().filter { $0 != "--fast" }
guard let imgPath = positional.first else {
  fputs("Usage: ocr_vision [--fast] <image_path>\n", stderr)
  exit(1)
}
let url = URL(fileURLWithPath: imgPath)
guard let nsImage = NSImage(contentsOf: url),
  let tiff = nsImage.tiffRepresentation,
  let bitmap = NSBitmapImageRep(data: tiff),
  let cgImage = bitmap.cgImage
else {
  fputs("Failed to load image: \(imgPath)\n", stderr)
  exit(2)
}

let imgW = Double(cgImage.width)
let imgH = Double(cgImage.height)

let request = VNRecognizeTextRequest()
request.recognitionLevel = isFast ? .fast : .accurate
request.usesLanguageCorrection = !isFast
request.recognitionLanguages = ["zh-Hans", "en-US"]

let handler = VNImageRequestHandler(cgImage: cgImage, options: [:])
do {
  try handler.perform([request])
} catch {
  fputs("Vision error: \(error)\n", stderr)
  exit(3)
}

var items: [[String: Any]] = []
if let obsList = request.results {
  for obs in obsList {
    guard let top = obs.topCandidates(1).first else { continue }
    let bb = obs.boundingBox
    // Vision 坐标原点在左下角，转换为左上角像素坐标
    let x = Int(round(bb.origin.x * imgW))
    let y = Int(round((1.0 - bb.origin.y - bb.size.height) * imgH))
    let w = Int(round(bb.size.width * imgW))
    let h = Int(round(bb.size.height * imgH))
    items.append([
      "text": top.string,
      "x": x,
      "y": y,
      "w": w,
      "h": h,
      "conf": Double(round(top.confidence * 1000) / 1000),
    ])
  }
}

items.sort { a, b in
  let ya = a["y"] as? Int ?? 0
  let yb = b["y"] as? Int ?? 0
  if abs(ya - yb) < 12 {
    return (a["x"] as? Int ?? 0) < (b["x"] as? Int ?? 0)
  }
  return ya < yb
}

let output: [String: Any] = [
  "width": Int(imgW),
  "height": Int(imgH),
  "items": items,
]

let data = try JSONSerialization.data(withJSONObject: output, options: [.prettyPrinted])
if let str = String(data: data, encoding: .utf8) {
  print(str)
}
