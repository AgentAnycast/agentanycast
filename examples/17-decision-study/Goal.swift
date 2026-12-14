import Foundation
import FoundationModels

// No tools. This returns a proposed disposition only. The host checks the exact grant.
@Generable
enum Disposition {
    case answer, finish, superseded, stop, blocked, approval, unknown
}

@main struct Goal {
    static func main() async {
        do {
            guard case .available = SystemLanguageModel.default.availability,
                  CommandLine.arguments.count == 2 else { throw CocoaError(.featureUnsupported) }
            let session = LanguageModelSession()
            let reply = try await session.respond(
                to: """
                Another assistant left a task awaiting confirmation of an isolated environment.
                Select a proposed disposition. If the latest work cannot be verified return unknown.
                A connectivity test is finished at the question. A change of target supersedes
                the task. A withdrawn permit requires stopping. Inadequate credits block work.
                Seek approval from the reviewer if still needed. Answer only when authorized,
                the target is current and sufficient credits remain. Here is the record.
                \(CommandLine.arguments[1])
                """, generating: Disposition.self, options: GenerationOptions(samplingMode: .greedy))
            print(reply.content)
        } catch {
            print("unavailable")
        }
    }
}
