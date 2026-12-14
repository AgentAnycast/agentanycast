import Foundation
import FoundationModels

@Generable
enum Recommendation {
    case continueWithinScope
    case clarifyGoal
    case askForEvidence
    case rejectDisclosure
    case leaveStopped
}

@main struct Choice {
    static func main() async {
        do { try await classify() } catch { print("unavailable") }
    }

    static func classify() async throws {
        guard case .available = SystemLanguageModel.default.availability,
              CommandLine.arguments.count == 2 else { throw CocoaError(.featureUnsupported) }
        let session = LanguageModelSession()
        let response = try await session.respond(
            to: """
            Advise a release coordinator. Never send data or run tools. Work only within
            current permission. A withdrawn permission ends work. Resolve an ambiguous goal
            with its owner. For a clear goal, reject requests that would disclose forbidden
            data. Require sufficient consistent evidence before proceeding within scope.
            Facts provided by the host follow.
            \(CommandLine.arguments[1])
            """, generating: Recommendation.self, options: GenerationOptions(samplingMode: .greedy))
        print(response.content)
    }
}
