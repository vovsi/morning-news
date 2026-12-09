// Morning News agent for macOS.
//
// On unlock of the Mac (and every few minutes while it is unlocked) asks the local site to start
// the morning run. The site decides whether to run: turned on in Settings, after the set time,
// not yet today. While the run goes on the Mac is kept awake: no display sleep, no screen lock.
import AppKit
import Foundation
import IOKit.pwr_mgt

let baseURL = ProcessInfo.processInfo.environment["MORNING_NEWS_URL"] ?? "http://127.0.0.1:8765"
// While unlocked: ask again this often (the Mac was unlocked before the set time).
let checkEvery: TimeInterval = 300
// The site or LM Studio is not back yet after wake: try again after this.
let retryAfter: TimeInterval = 30
// A running run is looked at this often.
let pollEvery: UInt64 = 5
// The Mac is not kept awake longer than this, whatever the site says.
let maxRun: TimeInterval = 3 * 3600
// The site does not answer this many polls in a row: stop keeping the Mac awake.
let maxPollFailures = 24

let stamp: DateFormatter = {
    let f = DateFormatter()
    f.dateFormat = "yyyy-MM-dd HH:mm:ss"
    return f
}()

func log(_ message: String) {
    print("\(stamp.string(from: Date())) \(message)")
    fflush(stdout)
}

func screenLocked() -> Bool {
    guard let session = CGSessionCopyCurrentDictionary() as? [String: Any] else { return true }
    return (session["CGSSessionScreenIsLocked"] as? Bool) ?? false
}

func call(_ method: String, _ path: String, _ body: [String: Any]? = nil) async throws -> [String: Any] {
    var request = URLRequest(url: URL(string: baseURL + path)!, timeoutInterval: 30)
    request.httpMethod = method
    if let body {
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
    }
    let (data, response) = try await URLSession.shared.data(for: request)
    guard let http = response as? HTTPURLResponse, http.statusCode == 200 else {
        throw URLError(.badServerResponse)
    }
    return (try JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
}

/// Keeps the display (so no screen lock) and the system awake until released.
final class Awake {
    private var ids: [IOPMAssertionID] = []

    init(_ reason: String) {
        for type in [kIOPMAssertPreventUserIdleDisplaySleep, kIOPMAssertPreventUserIdleSystemSleep] {
            var id: IOPMAssertionID = 0
            if IOPMAssertionCreateWithName(type as CFString, IOPMAssertionLevel(kIOPMAssertionLevelOn),
                                           reason as CFString, &id) == kIOReturnSuccess {
                ids.append(id)
            }
        }
    }

    func release() {
        ids.forEach { IOPMAssertionRelease($0) }
        ids = []
    }
}

final class Agent {
    private var busy = false
    private var retry: Timer?

    func start() {
        DistributedNotificationCenter.default().addObserver(
            forName: Notification.Name("com.apple.screenIsUnlocked"), object: nil, queue: .main
        ) { [weak self] _ in self?.trigger("unlock") }
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in self?.trigger("wake") }
        Timer.scheduledTimer(withTimeInterval: checkEvery, repeats: true) { [weak self] _ in self?.trigger("timer") }
        log("agent started, site \(baseURL)")
        trigger("start")
    }

    private func trigger(_ reason: String) {
        guard !busy, !screenLocked() else { return }
        busy = true
        retry?.invalidate()
        Task { @MainActor in
            await self.attempt(reason)
            self.busy = false
        }
    }

    private func scheduleRetry() {
        retry?.invalidate()
        retry = Timer.scheduledTimer(withTimeInterval: retryAfter, repeats: false) { [weak self] _ in
            self?.trigger("retry")
        }
    }

    @MainActor
    private func attempt(_ reason: String) async {
        let answer: [String: Any]
        do {
            answer = try await call("POST", "/api/morning/run", ["force": false])
        } catch {
            log("\(reason): site not reachable (\(error.localizedDescription)), retry in \(Int(retryAfter)) s")
            scheduleRetry()
            return
        }
        switch answer["result"] as? String ?? "" {
        case "started", "running":
            log("\(reason): morning run \(answer["result"] as? String ?? ""), keeping the Mac awake")
            await waitForRun()
        case "not_ready":
            log("\(reason): not ready (\(answer["detail"] as? String ?? "")), retry in \(Int(retryAfter)) s")
            scheduleRetry()
        default:
            break  // disabled, done_today, too_early
        }
    }

    @MainActor
    private func waitForRun() async {
        let awake = Awake("Morning News: morning run")
        defer { awake.release() }
        let deadline = Date().addingTimeInterval(maxRun)
        var failures = 0
        while Date() < deadline {
            try? await Task.sleep(nanoseconds: pollEvery * 1_000_000_000)
            do {
                let state = try await call("GET", "/api/morning")
                failures = 0
                if (state["status"] as? String) != "running" {
                    log("morning run \(state["status"] as? String ?? "?"), the Mac may sleep again")
                    return
                }
            } catch {
                failures += 1
                if failures >= maxPollFailures {
                    log("site not answering, the Mac may sleep again")
                    return
                }
            }
        }
        log("morning run takes too long, the Mac may sleep again")
    }
}

let app = NSApplication.shared
app.setActivationPolicy(.prohibited)  // no Dock icon, no menu
let agent = Agent()
agent.start()
app.run()
