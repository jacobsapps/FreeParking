// UI-model checks only. Compile with FREE_PARKING_DEMO. No terminal adapters,
// session logs, recovery files, permissions prompts or window automation.
import Foundation

@main
struct GarageInteractionTests {
    @MainActor
    static func main() throws {
        precondition(PreviewMode.enabled)
        for operation in ["scan", "list"] {
            precondition(!QuitPolicy.mustWait(operation: operation, busy: true))
        }
        for operation in ["park", "park-all", "restore", "restore-all", "remove", "unarchive", "unknown"] {
            precondition(QuitPolicy.mustWait(operation: operation, busy: true))
            precondition(!QuitPolicy.mustWait(operation: operation, busy: false))
        }
        precondition(!QuitPolicy.mustWait(operation: nil, busy: false))
        precondition(QuitPolicy.mustWait(operation: nil, busy: true))
        let a = PreviewFixtures.cars[0].withStatus("restored", note: "Fictional match")
        let b = PreviewFixtures.cars[1]
        let garage = Garage()
        garage.load()
        garage.cars = [a, b]
        garage.windows = []
        garage.load() // Reattaching the view cannot reload/replace state.
        precondition(garage.cars.map(\.id) == [a.id,b.id] && garage.windows.isEmpty)

        // A click starts the decoration immediately without claiming recovery.
        let streaming = Garage()
        streaming.cars = [b]
        streaming.beginOpening(b.id)
        precondition(streaming.departingAt[b.id] != nil && streaming.cars.count == 1)
        var streamed = b.withStatus("restoring", note: "Opening")
        streamed.restoredTargets = ["0": .init(windowId: "returned", terminalId: "first")]
        streaming.applyProgress(.init(progress: "1 tab opened", car: streamed, phase: "checking"))
        precondition(streaming.cars[0].openedTabCount == 1 && streaming.archives.isEmpty)
        for index in 0..<4 {
            let saved = PreviewFixtures.car(id: "streamed-\(index)", date: "2026-10-27T12:00:00Z")
            streaming.applyProgress(.init(progress: "Recovery saved", car: saved.withStatus("saved_open", note: "Saved"), phase: "saved"))
            streaming.applyProgress(.init(progress: "Window parked", car: saved, phase: "parked"))
        }
        precondition(streaming.displayedCars.count == 5)
        precondition(streaming.arrivingAt["streamed-3"] != nil)

        // Legacy recovery journals can record every launch and still say
        // "restoring" when only title readback failed. Do not report missing tabs.
        var pendingTitles = a.withStatus("restoring", note: "Restoring tab 3.")
        pendingTitles.restoredTargets = Dictionary(uniqueKeysWithValues: a.tabs.indices.map {
            (String($0), ParkedCar.RestoredTarget(windowId: "fixture-window", terminalId: "fixture-\($0)"))
        })
        precondition(pendingTitles.allLaunchesRecorded)
        precondition(pendingTitles.hasReturned)
        precondition(garage.issue(for: pendingTitles) == nil)
        precondition(pendingTitles.statusLabel == "Opened, awaiting check")
        precondition(pendingTitles.tabNamesHelp == "1. Update the website\n2. Refactor the command parser\n3. Sketch a small prototype")
        var partial = pendingTitles
        partial.restoredTargets?.removeValue(forKey: "2")
        precondition(!partial.allLaunchesRecorded)
        precondition(partial.openedTabCount == 2 && partial.partialRestoreLabel == "2 of 3 tabs opened")
        precondition(pendingTitles.openedTabCount == 3 && pendingTitles.partialRestoreLabel == nil)
        precondition(garage.issue(for: partial)?.summary == "Opening incomplete")
        var ambiguous = pendingTitles
        ambiguous.pendingTab = 2
        precondition(!ambiguous.allLaunchesRecorded)

        let failedParking = b.withStatus("attention", note: "Parking did not finish")
        precondition(garage.issue(for: failedParking)?.summary == "Parking incomplete")
        let acknowledgedFailure = pendingTitles.withStatus("attention", note: "Old failed acknowledgement")
        precondition(acknowledgedFailure.allLaunchesRecorded)
        precondition(acknowledgedFailure.statusLabel == "Opened, awaiting check")
        precondition(garage.issue(for: acknowledgedFailure) == nil)

        garage.removeCar(a)
        precondition(garage.cars.map(\.id) == [b.id])
        precondition(garage.archives.map(\.id) == [a.id])
        precondition(garage.archivePulse == 1 && garage.archiveAcknowledged)
        garage.removeCar(a) // Stale action cannot affect another car.
        precondition(garage.archivePulse == 1)
        garage.busy = true
        garage.removeCar(b)
        precondition(garage.cars.map(\.id) == [b.id])
        garage.busy = false
        garage.removeCar(b) // Unopened cars archive without any confirmation.
        precondition(garage.cars.isEmpty && garage.archives.count == 2)
        precondition(garage.archivePulse == 2)
        garage.bringBack(b)
        precondition(garage.cars.map(\.id) == [b.id])
        precondition(garage.cars[0].tabs.count == b.tabs.count)

        garage.cars = [a, b]
        garage.open(b)
        precondition(garage.cars.map(\.id) == [a.id])
        precondition(garage.archives.contains { $0.id == b.id })
        precondition(garage.departingAt[b.id] != nil)
        garage.bringBack(b)
        precondition(Set(garage.cars.map(\.id)) == Set([a.id, b.id]))
        precondition(garage.selectedCar == nil && garage.recoveryCar == nil)

        garage.scan()
        precondition(garage.windows.count == 1)
        garage.park(garage.windows[0])
        precondition(garage.cars.count == 3)
        precondition(Set(garage.cars.map(\.id)).count == 3)
        precondition(garage.cars.contains { $0.id == a.id } && garage.cars.contains { $0.id == b.id })
        precondition(garage.windows.isEmpty)

        // The primary actions work without first visiting a scan/review screen.
        let direct = Garage()
        direct.load()
        direct.parkAll()
        precondition(direct.cars.count == 1 && direct.selectedWindow == nil)
        direct.parkAll()
        precondition(direct.cars.count == 2)
        for car in direct.cars { direct.open(car) }
        precondition(direct.cars.isEmpty && direct.archives.count == 2)
        direct.windows = [PreviewFixtures.window, PreviewFixtures.unsupportedWindow]
        let before = direct.cars.count
        direct.parkAll()
        precondition(direct.cars.count == before && direct.problem != nil)
        direct.problem = nil
        direct.windows = [PreviewFixtures.window, PreviewFixtures.window]
        direct.parkAll()
        precondition(direct.cars.count == before + 2 && direct.windows.isEmpty)

        do {
            _ = try LocalBackend.call(["scan"])
            preconditionFailure("Preview reached a terminal adapter")
        } catch is BackendError { /* Expected: denied before helper lookup. */ }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        let response = try decoder.decode(BackendResponse.self, from: Data(#"{"ok":true,"windows":[],"cars":[],"warnings":[],"verified_archived_ids":["sample-car"]}"#.utf8))
        precondition(response.verifiedArchivedIds == ["sample-car"])
        let journal = try decoder.decode(ParkedCar.self, from: Data(#"{"id":"fixture","created_at":"2026-10-08T09:00:00Z","status":"restoring","note":"Restoring tab 1.","file_path":"/fixture","tabs":[{"index":0,"title":"Actual tab name","terminal_id":"original","provider":"shell","session_id":"","cwd":"/fixture","issue":""}],"restored_targets":{"0":{"window_id":"returned","terminal_id":"returned-tab","title_pending":true}},"pending_tab":null,"bounds_pending":false}"#.utf8))
        precondition(journal.allLaunchesRecorded)
        precondition(journal.tabNamesHelp == "1. Actual tab name")
        var unverifiedV2 = pendingTitles
        unverifiedV2.returnVerified = false
        precondition(unverifiedV2.allLaunchesRecorded && !unverifiedV2.hasReturned)
        precondition(unverifiedV2.needsAttention && garage.issue(for: unverifiedV2) != nil)
        let checkingReply = try decoder.decode(BackendResponse.self, from: Data(#"{"ok":true,"windows":[],"cars":[],"warnings":[],"operation_status":"checking","operation_id":"owned-record"}"#.utf8))
        let completedReply = try decoder.decode(BackendResponse.self, from: Data(#"{"ok":true,"windows":[],"cars":[],"warnings":[],"operation_status":"completed","operation_id":"owned-record"}"#.utf8))
        var completionCalls: [[String]] = []
        let completed = try OperationCompletion.call(["restore", "owned-record"]) { args in
            completionCalls.append(args)
            return completionCalls.count < 3 ? checkingReply : completedReply
        }
        precondition(completed.operationStatus == "completed")
        precondition(completionCalls == [["restore", "owned-record"], ["check", "owned-record"], ["check", "owned-record"]])
        completionCalls = []
        let pending = try OperationCompletion.call(["restore", "owned-record"]) { args in
            completionCalls.append(args); return checkingReply
        }
        precondition(pending.operationStatus == "checking" && completionCalls.count == 3)
        precondition(completionCalls.filter { $0.first == "restore" }.count == 1)
        // A half-parked car finishes parking in the same click as its check,
        // and that click never reopens it.
        let halfParkedReply = try decoder.decode(BackendResponse.self, from: Data((#"{"ok":false,"windows":[],"warnings":[],"operation_status":"needs_action","operation_id":"fixture","cars":["#
            + String(decoding: try JSONSerialization.data(withJSONObject: ["id": "fixture", "created_at": "2026-10-08T09:00:00Z", "status": "finish_parking", "note": "", "file_path": "/fixture", "tabs": []]), as: UTF8.self) + "]}").utf8))
        completionCalls = []
        let finished = try OperationCompletion.call(["check", "fixture"]) { args in
            completionCalls.append(args)
            return args.first == "check" ? halfParkedReply : completedReply
        }
        precondition(finished.operationStatus == "completed")
        precondition(completionCalls == [["check", "fixture"], ["finish-parking", "fixture"]])
        completionCalls = []
        _ = try OperationCompletion.call(["check", "owned-record"]) { args in completionCalls.append(args); return completedReply }
        precondition(completionCalls == [["check", "owned-record"]])
        var checkingCar = unverifiedV2.withStatus("checking", note: "Original unconfirmed request")
        checkingCar.returnVerified = false
        precondition(checkingCar.isChecking && !checkingCar.hasReturned && !checkingCar.needsAttention)
        precondition(checkingCar.statusLabel == "Awaiting confirmation")
        precondition(garage.issue(for: checkingCar) == nil)
        let finishCar = checkingCar.withStatus("finish_parking", note: "Window closed")
        precondition(finishCar.canFinishParking && !finishCar.isChecking && !finishCar.hasReturned)
        precondition(!finishCar.needsAttention && finishCar.statusLabel == "Ready to finish parking")
        let confirmationReply = try decoder.decode(BackendResponse.self, from: Data(#"{"ok":true,"windows":[],"cars":[],"warnings":[],"confirmation":{"id":"challenge","entries":[{"terminal_id":"tab","window_number":1,"tab_number":2,"title":"Display name","name":"Saved name","session_id":"11111111-1111-4111-8111-111111111111","cwd":"/fixture"}]}}"#.utf8))
        precondition(confirmationReply.confirmation?.entries.first?.tabNumber == 2)
        precondition(confirmationReply.confirmation?.entries.first?.sessionId == "11111111-1111-4111-8111-111111111111")
        let confirmable = try decoder.decode(LiveWindow.self, from: Data(#"{"id":"w","title":"Window","can_park":false,"fingerprint":"","tabs":[{"index":0,"title":"Resumed","terminal_id":"tab","provider":"unknown","session_id":"","cwd":"","issue":"Confirm session","needs_confirmation":true}]}"#.utf8))
        precondition(!confirmable.canPark && confirmable.canConfirm)
        let preferences = try decoder.decode(BackendResponse.self, from: Data(#"{"ok":true,"windows":[],"cars":[],"warnings":[],"settings":{"auto_continue_interrupted":false,"continue_message":"continue now"}}"#.utf8))
        precondition(preferences.settings?.autoContinueInterrupted == false)
        precondition(preferences.settings?.continueMessage == "continue now")
        let fractional = try decoder.decode(ParkedCar.self, from: Data(#"{"id":"fixture","created_at":"2026-10-13T17:00:00.123456+00:00","status":"parked","note":"","file_path":"/fixture","tabs":[],"return_verified":false}"#.utf8))
        precondition(abs(fractional.date.timeIntervalSince1970 - 1791910800.123456) < 0.001)
        if let marker = CommandLine.arguments.firstIndex(of: "--backend-contract") {
            let data = try Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[marker + 1]))
            let replies = try decoder.decode([BackendResponse].self, from: data)
            precondition(replies.count == 3 && replies.allSatisfy(\.ok))
            precondition(replies[0].windows.count == 2 && replies[0].windows.allSatisfy(\.canPark))
            precondition(replies[1].cars.count == 1 && replies[1].cars[0].status == "parked")
            precondition(replies[1].cars[0].returnVerified == false)
            precondition(replies[1].cars[0].date > .distantPast)
            precondition(replies[2].cars.isEmpty && replies[2].archives?.count == 1)
            precondition(replies[2].archives?[0].returnVerified == true)
            precondition(replies[2].verifiedArchivedIds == [replies[1].cars[0].id])
        }
        print("UI-model checks passed: quit during refresh, mutation quit guard, immediate reversible archive, feedback, stale/busy guards, multiple cars, one-click parking, preview isolation.")
    }
}
