import Foundation
import UIKit
import WebKit
import Network
import AVFoundation
import MediaPlayer
import Capacitor

// MARK: - Extracted Stream Model

struct WaveExtractedStream {
    let url: String
    let mimeType: String
    let contentLength: Int64?
    let userAgent: String
    let expiresAt: Date
    let isBoundedRangePreferred: Bool

    var isValid: Bool {
        return Date() < expiresAt && !url.isEmpty
    }
}

// MARK: - Native YouTube InnerTube Extractor (On-Device Consumer IP)

final class WaveYouTubeExtractor {
    static let shared = WaveYouTubeExtractor()

    private struct ClientProfile {
        let name: String
        let clientName: String
        let clientVersion: String
        let apiKey: String
        let userAgent: String
        let xClientName: String
        let extraClientFields: [String: Any]
        let boundedRangePreferred: Bool
    }

    private let visionOSProfile = ClientProfile(
        name: "VISION_OS",
        clientName: "VISIONOS",
        clientVersion: "1.02",
        apiKey: "AIzaSyB-63vPrdThhKuerbB2N_l7Kwwcxj6yUAc",
        userAgent: "Mozilla/5.0 (Macintosh; Intel Mac OS X 15_7_3) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.0 Safari/605.1.15",
        xClientName: "101",
        extraClientFields: [
            "deviceMake": "Apple",
            "platform": "MOBILE",
            "osName": "visionOS",
            "osVersion": "26.5.23O471",
            "deviceModel": "RealityDevice17,1"
        ],
        boundedRangePreferred: false
    )

    private let androidVRProfile = ClientProfile(
        name: "ANDROID_VR",
        clientName: "ANDROID_VR",
        clientVersion: "1.65.10",
        apiKey: "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8",
        userAgent: "com.google.android.apps.youtube.vr.oculus/1.65.10 (Linux; U; Android 12L; eureka-user Build/SQ3A.220605.009.A1) gzip",
        xClientName: "28",
        extraClientFields: [
            "deviceMake": "Oculus",
            "deviceModel": "Quest 3",
            "osName": "Android",
            "osVersion": "12L",
            "androidSdkVersion": 32
        ],
        boundedRangePreferred: true
    )

    private let session: URLSession
    private let lock = NSLock()
    private var streamCache: [String: WaveExtractedStream] = [:]
    private var visitorCache: [String: (data: String, expiresAt: Date)] = [:]
    private var inflightWaiters: [String: [(WaveExtractedStream?) -> Void]] = [:]

    private init() {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 10.0
        config.timeoutIntervalForResource = 15.0
        config.httpMaximumConnectionsPerHost = 12
        self.session = URLSession(configuration: config)
    }

    func invalidate(videoId: String) {
        lock.lock()
        streamCache.removeValue(forKey: videoId)
        lock.unlock()
    }

    func getStream(videoId: String, forceRefresh: Bool = false, completion: @escaping (WaveExtractedStream?) -> Void) {
        if !forceRefresh {
            lock.lock()
            let cached = streamCache[videoId]
            lock.unlock()
            if let cached = cached, cached.isValid {
                completion(cached)
                return
            }
        } else {
            invalidate(videoId: videoId)
        }

        let cacheKey = "\(videoId):\(forceRefresh ? "r" : "n")"
        lock.lock()
        if inflightWaiters[cacheKey] != nil {
            inflightWaiters[cacheKey]?.append(completion)
            lock.unlock()
            return
        }
        inflightWaiters[cacheKey] = [completion]
        lock.unlock()

        let finish: (WaveExtractedStream?) -> Void = { [weak self] result in
            guard let self = self else {
                completion(result)
                return
            }
            if let result = result {
                self.lock.lock()
                self.streamCache[videoId] = result
                self.lock.unlock()
            }
            self.lock.lock()
            let waiters = self.inflightWaiters.removeValue(forKey: cacheKey) ?? []
            self.lock.unlock()
            for cb in waiters {
                cb(result)
            }
        }

        extractWithProfile(videoId: videoId, profile: visionOSProfile) { [weak self] primary in
            if let primary = primary {
                finish(primary)
                return
            }
            guard let self = self else {
                finish(nil)
                return
            }
            self.extractWithProfile(videoId: videoId, profile: self.androidVRProfile) { fallback in
                finish(fallback)
            }
        }
    }

    func prewarm(videoIds: [String]) {
        for rawId in videoIds.prefix(6) {
            let vid = rawId.trimmingCharacters(in: .whitespacesAndNewlines)
            guard Self.isValidYouTubeId(vid) else { continue }
            getStream(videoId: vid, forceRefresh: false) { _ in }
        }
    }

    static func isValidYouTubeId(_ id: String) -> Bool {
        guard id.count == 11 else { return false }
        let allowed = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
        return id.unicodeScalars.allSatisfy { allowed.contains($0) }
    }

    private func fetchVisitorData(profile: ClientProfile, completion: @escaping (String?) -> Void) {
        lock.lock()
        let cached = visitorCache[profile.name]
        lock.unlock()
        if let cached = cached, Date() < cached.expiresAt, !cached.data.isEmpty {
            completion(cached.data)
            return
        }

        guard let url = URL(string: "https://www.youtube.com/youtubei/v1/visitor_id?key=\(profile.apiKey)") else {
            completion(nil)
            return
        }

        var clientObj: [String: Any] = [
            "clientName": profile.clientName,
            "clientVersion": profile.clientVersion,
            "hl": "en",
            "gl": "US"
        ]
        for (k, v) in profile.extraClientFields {
            clientObj[k] = v
        }

        let body: [String: Any] = ["context": ["client": clientObj]]
        var req = URLRequest(url: url)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue(profile.userAgent, forHTTPHeaderField: "User-Agent")
        req.setValue(profile.xClientName, forHTTPHeaderField: "X-Youtube-Client-Name")
        req.httpBody = try? JSONSerialization.data(withJSONObject: body)

        session.dataTask(with: req) { [weak self] data, _, _ in
            guard
                let data = data,
                let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                let respCtx = json["responseContext"] as? [String: Any],
                let visitorData = respCtx["visitorData"] as? String,
                !visitorData.isEmpty
            else {
                completion(nil)
                return
            }
            self?.lock.lock()
            self?.visitorCache[profile.name] = (visitorData, Date().addingTimeInterval(1200))
            self?.lock.unlock()
            completion(visitorData)
        }.resume()
    }

    private func extractWithProfile(videoId: String, profile: ClientProfile, completion: @escaping (WaveExtractedStream?) -> Void) {
        fetchVisitorData(profile: profile) { [weak self] visitorData in
            guard let self = self else {
                completion(nil)
                return
            }
            guard let url = URL(string: "https://www.youtube.com/youtubei/v1/player?key=\(profile.apiKey)&prettyPrint=false") else {
                completion(nil)
                return
            }

            var clientObj: [String: Any] = [
                "clientName": profile.clientName,
                "clientVersion": profile.clientVersion,
                "hl": "en",
                "gl": "US"
            ]
            for (k, v) in profile.extraClientFields {
                clientObj[k] = v
            }
            if let vd = visitorData, !vd.isEmpty {
                clientObj["visitorData"] = vd
            }

            let payload: [String: Any] = [
                "videoId": videoId,
                "context": ["client": clientObj],
                "contentCheckOk": true,
                "racyCheckOk": true
            ]

            var req = URLRequest(url: url)
            req.httpMethod = "POST"
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.setValue(profile.userAgent, forHTTPHeaderField: "User-Agent")
            req.setValue(profile.xClientName, forHTTPHeaderField: "X-Youtube-Client-Name")
            if let vd = visitorData, !vd.isEmpty {
                req.setValue(vd, forHTTPHeaderField: "X-Goog-Visitor-Id")
            }
            req.httpBody = try? JSONSerialization.data(withJSONObject: payload)

            self.session.dataTask(with: req) { data, _, _ in
                guard
                    let data = data,
                    let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                    let playability = json["playabilityStatus"] as? [String: Any],
                    let status = playability["status"] as? String,
                    status == "OK",
                    let streamingData = json["streamingData"] as? [String: Any],
                    let adaptive = streamingData["adaptiveFormats"] as? [[String: Any]]
                else {
                    completion(nil)
                    return
                }

                // Prefer direct m4a/aac formats (native AVPlayer container support on iOS)
                var bestFormat: [String: Any]?
                var bestScore: Double = -1.0

                for fmt in adaptive {
                    guard
                        let directUrl = fmt["url"] as? String,
                        !directUrl.isEmpty,
                        let mime = (fmt["mimeType"] as? String)?.lowercased(),
                        mime.contains("audio/")
                    else { continue }

                    // iOS AVPlayer plays audio/mp4 (AAC) natively; avoid webm/opus when mp4 is available
                    let isMp4 = mime.contains("audio/mp4")
                    let itag = (fmt["itag"] as? Int) ?? 0
                    let bitrate = Double((fmt["bitrate"] as? Int) ?? (fmt["averageBitrate"] as? Int) ?? 0)
                    let score = (isMp4 ? 10_000_000.0 : 0.0) + (itag == 140 ? 500_000.0 : 0.0) + bitrate
                    if score > bestScore {
                        bestScore = score
                        bestFormat = fmt
                    }
                }

                guard
                    let chosen = bestFormat,
                    let streamUrl = chosen["url"] as? String,
                    let mimeRaw = chosen["mimeType"] as? String
                else {
                    completion(nil)
                    return
                }

                let mimeBase = mimeRaw.components(separatedBy: ";").first?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "audio/mp4"
                var totalLen: Int64?
                if let clStr = chosen["contentLength"] as? String, let parsed = Int64(clStr) {
                    totalLen = parsed
                } else if let clInt = chosen["contentLength"] as? Int64 {
                    totalLen = clInt
                }

                let expiry = Self.extractExpiry(from: streamUrl)
                completion(WaveExtractedStream(
                    url: streamUrl,
                    mimeType: mimeBase,
                    contentLength: totalLen,
                    userAgent: profile.userAgent,
                    expiresAt: expiry,
                    isBoundedRangePreferred: profile.boundedRangePreferred
                ))
            }.resume()
        }
    }

    private static func extractExpiry(from urlString: String) -> Date {
        if let comps = URLComponents(string: urlString),
           let expireItem = comps.queryItems?.first(where: { $0.name == "expire" }),
           let ts = TimeInterval(expireItem.value ?? "") {
            // 5-minute safety margin before upstream expiration
            return Date(timeIntervalSince1970: max(Date().timeIntervalSince1970 + 60, ts - 300))
        }
        return Date().addingTimeInterval(1500)
    }
}

// MARK: - Loopback HTTP Proxy Server (127.0.0.1 Only)

final class WaveLoopbackProxy {
    static let shared = WaveLoopbackProxy()

    private var listener: NWListener?
    private let queue = DispatchQueue(label: "com.garikipati.wave.loopback", qos: .userInitiated)
    private let streamSession: URLSession
    private(set) var port: UInt16 = 0

    var baseURL: String? {
        return port > 0 ? "http://127.0.0.1:\(port)" : nil
    }

    private init() {
        let cfg = URLSessionConfiguration.ephemeral
        cfg.timeoutIntervalForRequest = 15.0
        cfg.timeoutIntervalForResource = 60.0
        cfg.httpMaximumConnectionsPerHost = 12
        self.streamSession = URLSession(configuration: cfg)
    }

    func startIfNeededSync(timeout: TimeInterval = 1.0) -> UInt16 {
        if port > 0, listener != nil {
            return port
        }
        let sem = DispatchSemaphore(value: 0)
        startIfNeeded { _ in
            sem.signal()
        }
        _ = sem.wait(timeout: .now() + timeout)
        return port
    }

    func startIfNeeded(completion: ((UInt16) -> Void)? = nil) {
        if port > 0, listener != nil {
            completion?(port)
            return
        }

        let preferredPorts: [UInt16] = [48291, 0]
        startWithPorts(preferredPorts, completion: completion)
    }

    private func startWithPorts(_ ports: [UInt16], completion: ((UInt16) -> Void)?) {
        guard let targetPort = ports.first else {
            completion?(0)
            return
        }

        do {
            let params = NWParameters.tcp
            params.allowLocalEndpointReuse = true
            params.requiredLocalEndpoint = NWEndpoint.hostPort(
                host: NWEndpoint.Host("127.0.0.1"),
                port: targetPort == 0 ? .any : (NWEndpoint.Port(rawValue: targetPort) ?? .any)
            )

            let nwListener = try NWListener(using: params)
            nwListener.stateUpdateHandler = { [weak self] state in
                guard let self = self else { return }
                switch state {
                case .ready:
                    if let assignedPort = nwListener.port?.rawValue {
                        self.port = assignedPort
                        print("WaveLoopbackProxy listening on http://127.0.0.1:\(assignedPort)")
                        completion?(assignedPort)
                    }
                case .failed:
                    nwListener.cancel()
                    self.listener = nil
                    if ports.count > 1 {
                        self.startWithPorts(Array(ports.dropFirst()), completion: completion)
                    } else {
                        completion?(0)
                    }
                default:
                    break
                }
            }
            nwListener.newConnectionHandler = { [weak self] conn in
                self?.handleConnection(conn)
            }
            self.listener = nwListener
            nwListener.start(queue: queue)
        } catch {
            if ports.count > 1 {
                startWithPorts(Array(ports.dropFirst()), completion: completion)
            } else {
                completion?(0)
            }
        }
    }

    private func handleConnection(_ connection: NWConnection) {
        connection.start(queue: queue)
        receiveHTTPRequest(on: connection, buffer: Data())
    }

    private func receiveHTTPRequest(on connection: NWConnection, buffer: Data) {
        connection.receive(minimumIncompleteLength: 1, maximumLength: 65536) { [weak self] data, _, isComplete, error in
            guard let self = self else {
                connection.cancel()
                return
            }
            if error != nil {
                connection.cancel()
                return
            }
            var acc = buffer
            if let data = data {
                acc.append(data)
            }

            let separator = Data("\r\n\r\n".utf8)
            if let headerRange = acc.range(of: separator) {
                let headerData = acc.subdata(in: 0..<headerRange.lowerBound)
                let bodyStart = headerRange.upperBound
                guard let headerText = String(data: headerData, encoding: .utf8) else {
                    self.sendError(on: connection, status: 400, message: "Bad Request")
                    return
                }
                let lines = headerText.components(separatedBy: "\r\n")
                guard let reqLine = lines.first else {
                    self.sendError(on: connection, status: 400, message: "Bad Request")
                    return
                }
                var headers: [String: String] = [:]
                for line in lines.dropFirst() {
                    if let idx = line.firstIndex(of: ":") {
                        let k = line[..<idx].trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
                        let v = line[line.index(after: idx)...].trimmingCharacters(in: .whitespacesAndNewlines)
                        headers[k] = v
                    }
                }
                let contentLen = Int(headers["content-length"] ?? "0") ?? 0
                let currentBody = acc.subdata(in: bodyStart..<acc.count)
                if currentBody.count < contentLen && !isComplete {
                    self.receiveHTTPRequest(on: connection, buffer: acc)
                    return
                }
                let parts = reqLine.split(separator: " ", omittingEmptySubsequences: true)
                guard parts.count >= 2 else {
                    self.sendError(on: connection, status: 400, message: "Malformed request line")
                    return
                }
                let method = String(parts[0]).uppercased()
                let rawTarget = String(parts[1])
                self.dispatchRequest(method: method, target: rawTarget, headers: headers, body: currentBody, connection: connection)
                return
            }

            if isComplete || acc.count > 131072 {
                self.sendError(on: connection, status: 400, message: "Incomplete HTTP headers")
            } else {
                self.receiveHTTPRequest(on: connection, buffer: acc)
            }
        }
    }

    private func dispatchRequest(method: String, target: String, headers: [String: String], body: Data, connection: NWConnection) {
        if method == "OPTIONS" {
            sendEmpty(on: connection, status: 204, extraHeaders: corsHeaders())
            return
        }

        let pathOnly = target.components(separatedBy: "?").first ?? target

        if pathOnly == "/api/stream/prewarm" && method == "POST" {
            if let json = try? JSONSerialization.jsonObject(with: body) as? [String: Any],
               let ids = json["video_ids"] as? [String] {
                WaveYouTubeExtractor.shared.prewarm(videoIds: ids)
            }
            let payload = Data("{\"cached\":[],\"queued\":[],\"proxy_degraded\":false}".utf8)
            sendJSON(on: connection, status: 200, data: payload)
            return
        }

        if pathOnly.hasPrefix("/api/stream/") && (method == "GET" || method == "HEAD") {
            let videoId = String(pathOnly.dropFirst("/api/stream/".count)).trimmingCharacters(in: .whitespacesAndNewlines)
            guard WaveYouTubeExtractor.isValidYouTubeId(videoId) else {
                sendError(on: connection, status: 400, message: "Invalid video ID")
                return
            }
            handleStreamRequest(videoId: videoId, isHead: method == "HEAD", rangeHeader: headers["range"], retried: false, connection: connection)
            return
        }

        sendError(on: connection, status: 404, message: "Not Found")
    }

    private func handleStreamRequest(videoId: String, isHead: Bool, rangeHeader: String?, retried: Bool, connection: NWConnection) {
        WaveYouTubeExtractor.shared.getStream(videoId: videoId, forceRefresh: retried) { [weak self] extracted in
            guard let self = self else {
                connection.cancel()
                return
            }
            guard let stream = extracted, let upstreamURL = URL(string: stream.url) else {
                self.sendError(on: connection, status: 502, message: "Audio extraction failed")
                return
            }

            let parsedRange = self.parseRange(rangeHeader)
            let reqStart = parsedRange.start
            let chunkWindow: Int64 = 524288
            let resolvedEnd: Int64?
            if isHead {
                resolvedEnd = 1
            } else if let explicitEnd = parsedRange.end {
                resolvedEnd = min(explicitEnd, reqStart + 2097151)
            } else if stream.isBoundedRangePreferred || rangeHeader != nil {
                if let total = stream.contentLength, total > 0 {
                    resolvedEnd = min(total - 1, reqStart + chunkWindow - 1)
                } else {
                    resolvedEnd = reqStart + chunkWindow - 1
                }
            } else if let total = stream.contentLength, total > 0 {
                resolvedEnd = min(total - 1, reqStart + chunkWindow - 1)
            } else {
                resolvedEnd = nil
            }

            var req = URLRequest(url: upstreamURL)
            req.httpMethod = "GET"
            req.setValue(stream.userAgent, forHTTPHeaderField: "User-Agent")
            req.setValue("*/*", forHTTPHeaderField: "Accept")
            req.setValue("identity", forHTTPHeaderField: "Accept-Encoding")
            if let end = resolvedEnd {
                req.setValue("bytes=\(reqStart)-\(end)", forHTTPHeaderField: "Range")
            } else if let rh = rangeHeader {
                req.setValue(rh, forHTTPHeaderField: "Range")
            }

            self.streamSession.dataTask(with: req) { [weak self] data, response, error in
                guard let self = self else {
                    connection.cancel()
                    return
                }
                guard let httpResp = response as? HTTPURLResponse, error == nil else {
                    if !retried {
                        self.handleStreamRequest(videoId: videoId, isHead: isHead, rangeHeader: rangeHeader, retried: true, connection: connection)
                    } else {
                        self.sendError(on: connection, status: 502, message: "Upstream request failed")
                    }
                    return
                }

                if (httpResp.statusCode == 403 || httpResp.statusCode == 404 || httpResp.statusCode == 410) && !retried {
                    self.handleStreamRequest(videoId: videoId, isHead: isHead, rangeHeader: rangeHeader, retried: true, connection: connection)
                    return
                }

                guard httpResp.statusCode == 200 || httpResp.statusCode == 206 else {
                    self.sendError(on: connection, status: 502, message: "Upstream HTTP \(httpResp.statusCode)")
                    return
                }

                let bodyData = isHead ? Data() : (data ?? Data())
                let cType = httpResp.value(forHTTPHeaderField: "Content-Type") ?? stream.mimeType
                var respHeaders = self.corsHeaders()
                respHeaders["Accept-Ranges"] = "bytes"
                respHeaders["Cache-Control"] = "no-cache"
                respHeaders["Content-Type"] = cType.hasPrefix("audio/") ? cType : stream.mimeType

                if let cr = httpResp.value(forHTTPHeaderField: "Content-Range") {
                    respHeaders["Content-Range"] = cr
                    if isHead {
                        respHeaders["Content-Length"] = "0"
                    } else {
                        respHeaders["Content-Length"] = "\(bodyData.count)"
                    }
                    self.sendHTTPResponse(on: connection, status: 206, reason: "Partial Content", headers: respHeaders, body: bodyData)
                } else {
                    let lenStr = isHead ? (httpResp.value(forHTTPHeaderField: "Content-Length") ?? "\(stream.contentLength ?? 0)") : "\(bodyData.count)"
                    respHeaders["Content-Length"] = lenStr
                    self.sendHTTPResponse(on: connection, status: httpResp.statusCode, reason: httpResp.statusCode == 206 ? "Partial Content" : "OK", headers: respHeaders, body: bodyData)
                }
            }.resume()
        }
    }

    private func parseRange(_ hdr: String?) -> (start: Int64, end: Int64?) {
        guard let hdr = hdr?.trimmingCharacters(in: .whitespacesAndNewlines),
              hdr.lowercased().hasPrefix("bytes=") else {
            return (0, nil)
        }
        let span = hdr.dropFirst("bytes=".count)
        let pieces = span.split(separator: "-", omittingEmptySubsequences: false)
        let s = pieces.first.flatMap { Int64($0) } ?? 0
        let e = pieces.count > 1 ? Int64(pieces[1]) : nil
        return (max(0, s), e)
    }

    private func corsHeaders() -> [String: String] {
        return [
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, HEAD, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Range, Content-Type, Accept",
            "Access-Control-Expose-Headers": "Content-Range, Accept-Ranges, Content-Length, Content-Type"
        ]
    }

    private func sendEmpty(on connection: NWConnection, status: Int, extraHeaders: [String: String]) {
        sendHTTPResponse(on: connection, status: status, reason: "No Content", headers: extraHeaders, body: Data())
    }

    private func sendJSON(on connection: NWConnection, status: Int, data: Data) {
        var hdrs = corsHeaders()
        hdrs["Content-Type"] = "application/json"
        hdrs["Content-Length"] = "\(data.count)"
        sendHTTPResponse(on: connection, status: status, reason: "OK", headers: hdrs, body: data)
    }

    private func sendError(on connection: NWConnection, status: Int, message: String) {
        let escaped = message.replacingOccurrences(of: "\"", with: "\\\"")
        let payload = Data("{\"detail\":\"\(escaped)\"}".utf8)
        sendJSON(on: connection, status: status, data: payload)
    }

    private func sendHTTPResponse(on connection: NWConnection, status: Int, reason: String, headers: [String: String], body: Data) {
        var head = "HTTP/1.1 \(status) \(reason)\r\n"
        for (k, v) in headers {
            head += "\(k): \(v)\r\n"
        }
        head += "Connection: close\r\n\r\n"
        var full = Data(head.utf8)
        full.append(body)
        connection.send(content: full, isComplete: true, completion: .contentProcessed { _ in
            connection.cancel()
        })
    }
}

// MARK: - Native AVPlayer Engine (Lock Screen + Background Continuity)

final class WaveNativeAudioController: NSObject {
    static let shared = WaveNativeAudioController()

    private let player = AVPlayer()
    private var timeObserver: Any?
    private var itemEndObserver: NSObjectProtocol?
    private var itemFailedObserver: NSObjectProtocol?
    private var statusObservation: NSKeyValueObservation?
    private var timeControlObservation: NSKeyValueObservation?
    private var interruptionObserver: NSObjectProtocol?
    private var routeChangeObserver: NSObjectProtocol?
    private var backgroundTaskId: UIBackgroundTaskIdentifier = .invalid
    private let artworkCache = NSCache<NSString, UIImage>()

    weak var webView: WKWebView?

    private var currentTrackId: String = ""
    private var currentTitle: String = ""
    private var currentArtist: String = ""
    private var currentAlbum: String = ""
    private var currentArtworkUrl: String = ""
    private var currentArtwork: UIImage?
    private var lastReportedTime: Double = 0
    private var lastReportedDuration: Double = 0
    private var isUserPaused: Bool = false
    private var didRetryCurrentTrack: Bool = false
    private var currentFallbackUrl: String = ""
    private var currentAuthToken: String = ""

    private override init() {
        super.init()
        player.automaticallyWaitsToMinimizeStalling = true
        player.actionAtItemEnd = .pause
        configureAudioSession()
        configureRemoteCommands()
        observeSystemNotifications()
    }

    func configureAudioSession() {
        do {
            let session = AVAudioSession.sharedInstance()
            try session.setCategory(.playback, mode: .default, options: [])
            try session.setActive(true)
        } catch {
            print("WaveNativeAudio AVAudioSession error: \(error)")
        }
    }

    func handleJSCommand(_ body: [String: Any]) {
        guard let action = body["action"] as? String else { return }
        switch action {
        case "play":
            let videoId = (body["videoId"] as? String) ?? ""
            let urlStr = (body["url"] as? String) ?? ""
            let authToken = (body["authToken"] as? String) ?? ""
            let title = (body["title"] as? String) ?? "Wave"
            let artist = (body["artist"] as? String) ?? ""
            let album = (body["album"] as? String) ?? ""
            let artwork = (body["artwork"] as? String) ?? ""
            let startTime = (body["startTime"] as? Double) ?? 0
            play(videoId: videoId, urlString: urlStr, authToken: authToken, title: title, artist: artist, album: album, artworkUrl: artwork, startTime: startTime)
        case "pause":
            pause()
        case "resume":
            resume()
        case "stop":
            stop()
        case "seek":
            if let seconds = body["time"] as? Double {
                seek(to: seconds)
            }
        case "volume":
            if let vol = body["volume"] as? Double {
                player.volume = Float(max(0.0, min(1.0, vol)))
            }
        case "metadata":
            updateMetadata(
                trackId: (body["videoId"] as? String) ?? currentTrackId,
                title: (body["title"] as? String) ?? currentTitle,
                artist: (body["artist"] as? String) ?? currentArtist,
                album: (body["album"] as? String) ?? currentAlbum,
                artworkUrl: (body["artwork"] as? String) ?? currentArtworkUrl
            )
        case "prewarm":
            if let ids = body["videoIds"] as? [String] {
                WaveYouTubeExtractor.shared.prewarm(videoIds: ids)
            }
        default:
            break
        }
    }

    private func play(videoId: String, urlString: String, authToken: String, title: String, artist: String, album: String, artworkUrl: String, startTime: Double, isRetry: Bool = false) {
        beginBackgroundTask()
        configureAudioSession()

        let resolvedUrlStr: String
        if WaveYouTubeExtractor.isValidYouTubeId(videoId), let loopBase = WaveLoopbackProxy.shared.baseURL {
            resolvedUrlStr = "\(loopBase)/api/stream/\(videoId)?codec=aac\(isRetry ? "&_r=\(Int(Date().timeIntervalSince1970))" : "")"
        } else {
            resolvedUrlStr = urlString
        }

        guard let assetURL = URL(string: resolvedUrlStr) else {
            emitEvent(type: "error", trackId: videoId, extra: ["message": "Invalid stream URL"])
            return
        }

        isUserPaused = false
        didRetryCurrentTrack = isRetry
        currentFallbackUrl = urlString
        currentAuthToken = authToken
        currentTrackId = videoId
        currentTitle = title
        currentArtist = artist
        currentAlbum = album
        lastReportedTime = max(0, startTime)
        lastReportedDuration = 0

        if artworkUrl != currentArtworkUrl {
            currentArtworkUrl = artworkUrl
            currentArtwork = nil
            loadArtwork(from: artworkUrl, expectedTrackId: videoId)
        }

        clearItemObservers()

        var assetOptions: [String: Any] = [:]
        if !authToken.isEmpty && !resolvedUrlStr.hasPrefix("http://127.0.0.1") {
            assetOptions["AVURLAssetHTTPHeaderFieldsKey"] = ["Authorization": "Bearer \(authToken)"]
        }
        let asset = AVURLAsset(url: assetURL, options: assetOptions.isEmpty ? nil : assetOptions)
        let item = AVPlayerItem(asset: asset)
        item.preferredForwardBufferDuration = 12.0

        observePlayerItem(item, trackId: videoId, seekStart: startTime)
        player.replaceCurrentItem(with: item)
        player.play()
        updateNowPlayingInfo()
        emitEvent(type: "loadstart", trackId: videoId)
    }

    func pause() {
        isUserPaused = true
        player.pause()
        updateNowPlayingInfo()
        emitEvent(type: "pause", trackId: currentTrackId)
    }

    func resume() {
        configureAudioSession()
        isUserPaused = false
        player.play()
        updateNowPlayingInfo()
        emitEvent(type: "playing", trackId: currentTrackId)
    }

    func stop() {
        isUserPaused = true
        clearItemObservers()
        player.pause()
        player.replaceCurrentItem(with: nil)
        currentTrackId = ""
        MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    }

    func seek(to seconds: Double) {
        let clamped = max(0, seconds)
        let cm = CMTime(seconds: clamped, preferredTimescale: 600)
        player.seek(to: cm, toleranceBefore: .zero, toleranceAfter: .zero) { [weak self] _ in
            guard let self = self else { return }
            self.lastReportedTime = clamped
            self.updateNowPlayingInfo()
            self.emitEvent(type: "timeupdate", trackId: self.currentTrackId, extra: [
                "currentTime": clamped,
                "duration": self.currentDuration()
            ])
        }
    }

    func updateMetadata(trackId: String, title: String, artist: String, album: String, artworkUrl: String) {
        guard trackId.isEmpty || trackId == currentTrackId else { return }
        if !title.isEmpty { currentTitle = title }
        currentArtist = artist
        currentAlbum = album
        if !artworkUrl.isEmpty && artworkUrl != currentArtworkUrl {
            currentArtworkUrl = artworkUrl
            loadArtwork(from: artworkUrl, expectedTrackId: currentTrackId)
        }
        updateNowPlayingInfo()
    }

    private func observePlayerItem(_ item: AVPlayerItem, trackId: String, seekStart: Double) {
        var didSeekInitial = seekStart <= 0.5
        statusObservation = item.observe(\.status, options: [.new]) { [weak self] observedItem, _ in
            guard let self = self, self.currentTrackId == trackId else { return }
            DispatchQueue.main.async {
                switch observedItem.status {
                case .readyToPlay:
                    self.endBackgroundTaskIfNeeded()
                    let dur = self.currentDuration()
                    if dur > 0 {
                        self.lastReportedDuration = dur
                        self.emitEvent(type: "durationchange", trackId: trackId, extra: ["duration": dur])
                    }
                    if !didSeekInitial {
                        didSeekInitial = true
                        let cm = CMTime(seconds: seekStart, preferredTimescale: 600)
                        self.player.seek(to: cm)
                    }
                    self.emitEvent(type: "canplay", trackId: trackId, extra: ["duration": dur])
                    if !self.isUserPaused && self.player.rate == 0 {
                        self.player.play()
                    }
                    self.updateNowPlayingInfo()
                case .failed:
                    if !self.didRetryCurrentTrack && !self.isUserPaused && WaveYouTubeExtractor.isValidYouTubeId(trackId) {
                        WaveYouTubeExtractor.shared.invalidate(videoId: trackId)
                        self.play(
                            videoId: trackId,
                            urlString: self.currentFallbackUrl,
                            authToken: self.currentAuthToken,
                            title: self.currentTitle,
                            artist: self.currentArtist,
                            album: self.currentAlbum,
                            artworkUrl: self.currentArtworkUrl,
                            startTime: self.lastReportedTime,
                            isRetry: true
                        )
                        return
                    }
                    self.endBackgroundTaskIfNeeded()
                    let msg = observedItem.error?.localizedDescription ?? "AVPlayer item failed"
                    self.emitEvent(type: "error", trackId: trackId, extra: ["message": msg])
                default:
                    break
                }
            }
        }

        timeControlObservation = player.observe(\.timeControlStatus, options: [.new]) { [weak self] p, _ in
            guard let self = self, self.currentTrackId == trackId else { return }
            DispatchQueue.main.async {
                switch p.timeControlStatus {
                case .playing:
                    self.endBackgroundTaskIfNeeded()
                    self.updateNowPlayingInfo()
                    self.emitEvent(type: "playing", trackId: trackId, extra: [
                        "currentTime": self.currentElapsedTime(),
                        "duration": self.currentDuration()
                    ])
                case .waitingToPlayAtSpecifiedRate:
                    self.emitEvent(type: "waiting", trackId: trackId)
                case .paused:
                    self.updateNowPlayingInfo()
                    if self.isUserPaused {
                        self.emitEvent(type: "pause", trackId: trackId)
                    }
                @unknown default:
                    break
                }
            }
        }

        let interval = CMTime(seconds: 0.25, preferredTimescale: 600)
        timeObserver = player.addPeriodicTimeObserver(forInterval: interval, queue: .main) { [weak self] time in
            guard let self = self, self.currentTrackId == trackId else { return }
            let sec = CMTimeGetSeconds(time)
            if sec.isFinite && sec >= 0 {
                self.lastReportedTime = sec
            }
            let dur = self.currentDuration()
            if dur > 0 && abs(dur - self.lastReportedDuration) > 0.25 {
                self.lastReportedDuration = dur
                self.updateNowPlayingInfo()
                self.emitEvent(type: "durationchange", trackId: trackId, extra: ["duration": dur])
            }
            if UIApplication.shared.applicationState != .background {
                self.emitEvent(type: "timeupdate", trackId: trackId, extra: [
                    "currentTime": self.lastReportedTime,
                    "duration": dur
                ])
            }
        }

        itemEndObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: item,
            queue: .main
        ) { [weak self] _ in
            guard let self = self, self.currentTrackId == trackId else { return }
            self.beginBackgroundTask()
            self.emitEvent(type: "ended", trackId: trackId)
        }

        itemFailedObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemFailedToPlayToEndTime,
            object: item,
            queue: .main
        ) { [weak self] note in
            guard let self = self, self.currentTrackId == trackId else { return }
            let err = (note.userInfo?[AVPlayerItemFailedToPlayToEndTimeErrorKey] as? Error)?.localizedDescription ?? "Stream failed"
            self.emitEvent(type: "error", trackId: trackId, extra: ["message": err])
        }
    }

    private func clearItemObservers() {
        statusObservation?.invalidate()
        statusObservation = nil
        timeControlObservation?.invalidate()
        timeControlObservation = nil
        if let obs = timeObserver {
            player.removeTimeObserver(obs)
            timeObserver = nil
        }
        if let endObs = itemEndObserver {
            NotificationCenter.default.removeObserver(endObs)
            itemEndObserver = nil
        }
        if let failObs = itemFailedObserver {
            NotificationCenter.default.removeObserver(failObs)
            itemFailedObserver = nil
        }
    }

    private func currentElapsedTime() -> Double {
        let sec = CMTimeGetSeconds(player.currentTime())
        return (sec.isFinite && sec >= 0) ? sec : lastReportedTime
    }

    private func currentDuration() -> Double {
        guard let item = player.currentItem else { return lastReportedDuration }
        let sec = CMTimeGetSeconds(item.duration)
        return (sec.isFinite && sec > 0) ? sec : lastReportedDuration
    }

    private func updateNowPlayingInfo() {
        guard !currentTrackId.isEmpty else { return }
        var info: [String: Any] = [
            MPMediaItemPropertyTitle: currentTitle.isEmpty ? "Wave" : currentTitle,
            MPMediaItemPropertyArtist: currentArtist.isEmpty ? "Wave Music" : currentArtist,
            MPNowPlayingInfoPropertyElapsedPlaybackTime: currentElapsedTime(),
            MPNowPlayingInfoPropertyPlaybackRate: (player.timeControlStatus == .playing || (!isUserPaused && player.rate > 0)) ? 1.0 : 0.0
        ]
        if !currentAlbum.isEmpty {
            info[MPMediaItemPropertyAlbumTitle] = currentAlbum
        }
        let dur = currentDuration()
        if dur > 0 {
            info[MPMediaItemPropertyPlaybackDuration] = dur
        }
        if let img = currentArtwork {
            info[MPMediaItemPropertyArtwork] = MPMediaItemArtwork(boundsSize: img.size) { _ in img }
        }
        MPNowPlayingInfoCenter.default().nowPlayingInfo = info
    }

    private func loadArtwork(from urlStr: String, expectedTrackId: String) {
        if let cached = artworkCache.object(forKey: urlStr as NSString) {
            self.currentArtwork = cached
            self.updateNowPlayingInfo()
            return
        }
        guard let url = URL(string: urlStr), urlStr.hasPrefix("http") else { return }
        URLSession.shared.dataTask(with: url) { [weak self] data, _, _ in
            guard let self = self, let data = data, let img = UIImage(data: data) else { return }
            self.artworkCache.setObject(img, forKey: urlStr as NSString)
            DispatchQueue.main.async {
                if self.currentTrackId == expectedTrackId {
                    self.currentArtwork = img
                    self.updateNowPlayingInfo()
                }
            }
        }.resume()
    }

    func configureRemoteCommands() {
        let center = MPRemoteCommandCenter.shared()

        // Ensure lock screen shows Next / Previous Track instead of +/-10s skip buttons
        center.skipForwardCommand.removeTarget(nil)
        center.skipBackwardCommand.removeTarget(nil)
        center.seekForwardCommand.removeTarget(nil)
        center.seekBackwardCommand.removeTarget(nil)
        center.skipForwardCommand.isEnabled = false
        center.skipBackwardCommand.isEnabled = false
        center.seekForwardCommand.isEnabled = false
        center.seekBackwardCommand.isEnabled = false

        center.nextTrackCommand.removeTarget(nil)
        center.nextTrackCommand.isEnabled = true
        center.nextTrackCommand.addTarget { [weak self] _ in
            self?.beginBackgroundTask()
            self?.evaluateJS("if (typeof Player !== 'undefined') Player.next();")
            return .success
        }

        center.previousTrackCommand.removeTarget(nil)
        center.previousTrackCommand.isEnabled = true
        center.previousTrackCommand.addTarget { [weak self] _ in
            self?.beginBackgroundTask()
            self?.evaluateJS("if (typeof Player !== 'undefined') Player.previous();")
            return .success
        }

        center.playCommand.removeTarget(nil)
        center.playCommand.isEnabled = true
        center.playCommand.addTarget { [weak self] _ in
            guard let self = self else { return .commandFailed }
            if !self.currentTrackId.isEmpty {
                self.resume()
            } else {
                self.evaluateJS("if (typeof Player !== 'undefined' && !Player.isPlaying) Player.togglePlay();")
            }
            return .success
        }

        center.pauseCommand.removeTarget(nil)
        center.pauseCommand.isEnabled = true
        center.pauseCommand.addTarget { [weak self] _ in
            guard let self = self else { return .commandFailed }
            if !self.currentTrackId.isEmpty {
                self.pause()
            } else {
                self.evaluateJS("if (typeof Player !== 'undefined' && Player.isPlaying) Player.togglePlay();")
            }
            return .success
        }

        center.togglePlayPauseCommand.removeTarget(nil)
        center.togglePlayPauseCommand.isEnabled = true
        center.togglePlayPauseCommand.addTarget { [weak self] _ in
            guard let self = self else { return .commandFailed }
            if !self.currentTrackId.isEmpty {
                if self.isUserPaused || self.player.rate == 0 {
                    self.resume()
                } else {
                    self.pause()
                }
            } else {
                self.evaluateJS("if (typeof Player !== 'undefined') Player.togglePlay();")
            }
            return .success
        }

        center.changePlaybackPositionCommand.removeTarget(nil)
        center.changePlaybackPositionCommand.isEnabled = true
        center.changePlaybackPositionCommand.addTarget { [weak self] event in
            guard let posEvent = event as? MPChangePlaybackPositionCommandEvent else { return .commandFailed }
            guard let self = self else { return .commandFailed }
            if !self.currentTrackId.isEmpty {
                self.seek(to: posEvent.positionTime)
            } else {
                self.evaluateJS("if (typeof Player !== 'undefined') Player.seekTo(\(posEvent.positionTime));")
            }
            return .success
        }

        UIApplication.shared.beginReceivingRemoteControlEvents()
    }

    private func observeSystemNotifications() {
        interruptionObserver = NotificationCenter.default.addObserver(
            forName: AVAudioSession.interruptionNotification,
            object: AVAudioSession.sharedInstance(),
            queue: .main
        ) { [weak self] note in
            guard let self = self,
                  let info = note.userInfo,
                  let rawType = info[AVAudioSessionInterruptionTypeKey] as? UInt,
                  let type = AVAudioSession.InterruptionType(rawValue: rawType) else { return }
            if type == .began {
                self.player.pause()
                self.updateNowPlayingInfo()
                self.emitEvent(type: "pause", trackId: self.currentTrackId)
            } else if type == .ended {
                let rawOpt = (info[AVAudioSessionInterruptionOptionKey] as? UInt) ?? 0
                if AVAudioSession.InterruptionOptions(rawValue: rawOpt).contains(.shouldResume) && !self.isUserPaused {
                    self.resume()
                }
            }
        }

        routeChangeObserver = NotificationCenter.default.addObserver(
            forName: AVAudioSession.routeChangeNotification,
            object: AVAudioSession.sharedInstance(),
            queue: .main
        ) { [weak self] note in
            guard let self = self,
                  let info = note.userInfo,
                  let rawReason = info[AVAudioSessionRouteChangeReasonKey] as? UInt,
                  let reason = AVAudioSession.RouteChangeReason(rawValue: rawReason) else { return }
            if reason == .oldDeviceUnavailable {
                self.pause()
            }
        }
    }

    private func beginBackgroundTask() {
        guard backgroundTaskId == .invalid else { return }
        backgroundTaskId = UIApplication.shared.beginBackgroundTask(withName: "WaveTrackTransition") { [weak self] in
            self?.endBackgroundTaskIfNeeded()
        }
    }

    private func endBackgroundTaskIfNeeded() {
        if backgroundTaskId != .invalid {
            UIApplication.shared.endBackgroundTask(backgroundTaskId)
            backgroundTaskId = .invalid
        }
    }

    private func emitEvent(type: String, trackId: String, extra: [String: Any] = [:]) {
        var payload: [String: Any] = ["type": type, "videoId": trackId]
        for (k, v) in extra { payload[k] = v }
        guard let jsonData = try? JSONSerialization.data(withJSONObject: payload),
              let jsonStr = String(data: jsonData, encoding: .utf8) else { return }
        evaluateJS("if (typeof window.__waveNativeOnEvent === 'function') window.__waveNativeOnEvent(\(jsonStr));")
    }

    private func evaluateJS(_ script: String) {
        DispatchQueue.main.async { [weak self] in
            self?.webView?.evaluateJavaScript(script, completionHandler: nil)
        }
    }
}

// MARK: - WKWebView Script Bridge & Custom Capacitor ViewController

final class WaveAudioMessageHandler: NSObject, WKScriptMessageHandler {
    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        guard message.name == "waveAudio", let dict = message.body as? [String: Any] else { return }
        WaveNativeAudioController.shared.handleJSCommand(dict)
    }
}

@objc(WaveBridgeViewController)
class WaveBridgeViewController: CAPBridgeViewController {
    private let messageHandler = WaveAudioMessageHandler()

    override open func webViewConfiguration(for instanceConfiguration: InstanceConfiguration) -> WKWebViewConfiguration {
        let config = super.webViewConfiguration(for: instanceConfiguration)
        let boundPort = WaveLoopbackProxy.shared.startIfNeededSync(timeout: 1.0)
        let resolvedPort = boundPort > 0 ? boundPort : 48291
        let streamBase = "http://127.0.0.1:\(resolvedPort)"

        let bridgeJS = """
        (function() {
            window.WAVE_NATIVE_IOS = true;
            window.WAVE_NATIVE_STREAM_BASE = "\(streamBase)";
            window.WaveNativePlayer = {
                play: function(payload) {
                    window.webkit.messageHandlers.waveAudio.postMessage(Object.assign({ action: 'play' }, payload || {}));
                },
                pause: function() {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'pause' });
                },
                resume: function() {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'resume' });
                },
                stop: function() {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'stop' });
                },
                seek: function(time) {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'seek', time: Number(time) || 0 });
                },
                setVolume: function(volume) {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'volume', volume: Number(volume) });
                },
                updateMetadata: function(payload) {
                    window.webkit.messageHandlers.waveAudio.postMessage(Object.assign({ action: 'metadata' }, payload || {}));
                },
                prewarm: function(videoIds) {
                    window.webkit.messageHandlers.waveAudio.postMessage({ action: 'prewarm', videoIds: Array.isArray(videoIds) ? videoIds : [] });
                }
            };
        })();
        """

        config.userContentController.removeScriptMessageHandler(forName: "waveAudio")
        config.userContentController.add(messageHandler, name: "waveAudio")
        config.userContentController.addUserScript(
            WKUserScript(source: bridgeJS, injectionTime: .atDocumentStart, forMainFrameOnly: false)
        )
        return config
    }

    override open func capacitorDidLoad() {
        super.capacitorDidLoad()
        WaveNativeAudioController.shared.webView = self.webView
        WaveNativeAudioController.shared.configureAudioSession()
        WaveNativeAudioController.shared.configureRemoteCommands()
    }
}
