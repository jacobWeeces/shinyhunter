// position-window <pid> <x> <y> <w> <h>
//
// Polls the AX API for the first window owned by <pid>, then sets its position
// and size. Used post-launch to enforce per-instance window geometry, since
// mGBA's qt.ini windowPos may be ignored if it falls outside current displays.
//
// Build: swiftc -O position_window.swift -o position-window
// Requires: Accessibility permission for the parent process.

import Cocoa
import ApplicationServices

let args = CommandLine.arguments
guard args.count == 6,
      let pid = pid_t(args[1]),
      let x = Double(args[2]),
      let y = Double(args[3]),
      let w = Double(args[4]),
      let h = Double(args[5]) else {
    FileHandle.standardError.write("usage: position-window PID X Y W H\n".data(using: .utf8)!)
    exit(2)
}

let app = AXUIElementCreateApplication(pid)

// Poll up to ~3s. mGBA's window typically appears 100-300ms post-spawn but
// can be slower under load. 60 attempts * 50ms = 3s.
for _ in 0..<60 {
    var windowsRef: CFTypeRef?
    let err = AXUIElementCopyAttributeValue(app, kAXWindowsAttribute as CFString, &windowsRef)
    if err == .success, let arr = windowsRef as? [AXUIElement], let win = arr.first {
        var pos = CGPoint(x: x, y: y)
        var size = CGSize(width: w, height: h)
        if let posValue = AXValueCreate(.cgPoint, &pos),
           let sizeValue = AXValueCreate(.cgSize, &size) {
            AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, posValue)
            AXUIElementSetAttributeValue(win, kAXSizeAttribute as CFString, sizeValue)
            // Apply position again after size (size can shift origin on some apps).
            AXUIElementSetAttributeValue(win, kAXPositionAttribute as CFString, posValue)
            exit(0)
        }
    }
    Thread.sleep(forTimeInterval: 0.05)
}

FileHandle.standardError.write("position-window: no window for pid \(pid) after 3s\n".data(using: .utf8)!)
exit(1)
