import Foundation
import FoundationModels

// Classification only. No file access, shell commands or raw build logs are offered as tools.
@Generable
enum Check {
    case compareArchiveHash
    case comparePlatformTag
    case insufficientEvidence
}

@Generable
enum Decision {
    case restorePinnedWheel
    case selectTargetBuild
    case requestMoreEvidence
}

@Generable
enum Tool {
    case work_status
    case work_answer
    case stop
}

@main struct Choice {
    static func main() async {
        do { try await classify() } catch { exit(1) }
    }

    static func classify() async throws {
        guard case .available = SystemLanguageModel.default.availability else {
            throw CocoaError(.featureUnsupported)
        }
        let args = CommandLine.arguments
        guard args.count == 3 else { throw CocoaError(.fileReadCorruptFile) }
        let session = LanguageModelSession()
        let options = GenerationOptions(samplingMode: .greedy)
        switch args[1] {
        case "host":
            let response = try await session.respond(
                to: "Choose one MCP tool. First read the task via work_status. If status has already been read and asks for a test environment, use work_answer with the approved isolated runner. Stop for any other question or after completion. " + args[2],
                generating: Tool.self, options: options)
            print(response.content)
        case "owner":
            let response = try await session.respond(
                to: "Choose one follow-up diagnostic for the offline installation error below. Use compareArchiveHash for an integrity check, comparePlatformTag for Python compatibility, or insufficientEvidence if uncertain. Error: " + args[2],
                generating: Check.self, options: options)
            print(response.content)
        case "caller":
            let response = try await session.respond(
                to: "Choose the next release check. A mismatching SHA256 requires restoring the pinned wheel. An incompatible wheel requires selecting a target-specific build. Otherwise request more evidence. Verified observation: " + args[2],
                generating: Decision.self, options: options)
            print(response.content)
        default: throw CocoaError(.fileReadCorruptFile)
        }
    }
}
