#include <chrono>
#include "ns3/core-module.h"
#include "ns3/network-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/csma-module.h"
#include "ns3/tap-bridge-module.h"
#include "ns3/nr-module.h"
#include "ns3/antenna-module.h"
#include "ns3/point-to-point-module.h"
#include "ns3/netanim-module.h"
#include "ns3/applications-module.h"
#include "json/json.h"
#include <vector>
#include <iostream>
#include <fstream>
#include <sstream>
#include <map>
#include <algorithm>
#include <fstream>
#include <iomanip>
#include "ns3/nr-ue-rrc.h" 
#include "ns3/traffic-control-helper.h"
#include "ns3/traffic-control-layer.h"
#include "ns3/ipv4-interface.h"
#include "ns3/arp-cache.h"
#include "ns3/eps-bearer.h"
#include "ns3/nr-point-to-point-epc-helper.h"
#include "ns3/nr-eps-bearer.h"
#include "ns3/nr-epc-tft.h"
#include "debug-functions.h"
#include "metrics-calc.h"
#include "ndt-dt-core.h"
#include "ndt-traffic.h"
#include "ns3/nr-ue-net-device.h"
#include "ns3/nr-ue-mac.h"
#include "ns3/nr-gnb-net-device.h"
#include "ns3/nr-gnb-mac.h"
#include "ns3/nr-bearer-stats-calculator.h"
#include "ns3/nr-common.h"
#include <set> 
#include <cctype> 
#include <curl/curl.h>
#include <cstdio>


using namespace ns3;

// Latest PT simulation timestamp successfully applied in the DT.
static double g_lastPtSourceSimTime = -1.0;

// Latest PT timestamps independently applied for each synchronized domain.
static double g_lastPtSourceSimTimeM = -1.0;
static double g_lastPtSourceSimTimeT = -1.0;
using namespace ns3::nr;

NS_LOG_COMPONENT_DEFINE("Ditto5GControl");

// ===========================================================================
// GLOBAL DECLARATIONS
// =========================================================================== 

bool g_debugMode = false;   // this variable to enable or disbale the debugging functions



// void ComputeBler() {
//     double interval = 1.0;
//     std::cout << "\n\033[1;35m--- 5G RADIO HEALTH (BLER %) ---\033[0m" << std::endl;

//     for (uint32_t i = 0; i < 4; ++i) {
//         uint16_t rnti = i + 1; // Vérifie tes RNTI dans les logs
//         uint32_t nodeId = i + 3;

//         // --- Downlink ---
//         uint32_t dlTotal = g_dlAck[rnti] + g_dlNack[rnti];
//         double dlBler = (dlTotal > 0) ? (static_cast<double>(g_dlNack[rnti]) / dlTotal) * 100.0 : 0.0;

//         // --- Uplink ---
//         uint32_t ulTotal = g_ulAck[rnti] + g_ulNack[rnti];
//         double ulBler = (ulTotal > 0) ? (static_cast<double>(g_ulNack[rnti]) / ulTotal) * 100.0 : 0.0;

//         if (dlTotal > 0 || ulTotal > 0) {
//             std::cout << "Node " << nodeId << " | DL BLER: " << dlBler << "% (" << dlTotal << " pks)"
//                       << " | UL BLER: " << ulBler << "% (" << ulTotal << " pks)" << std::endl;
//         } else {
//             std::cout << "Node " << nodeId << " | Status: Idle (No radio traffic detected)" << std::endl;
//         }

//         if (table_radio_5g.count(nodeId)) {
//             table_radio_5g[nodeId].blerDl = dlBler;
//             table_radio_5g[nodeId].blerUl = ulBler;
//         }

//         // Reset
//         g_dlAck[rnti] = 0; g_dlNack[rnti] = 0;
//         g_ulAck[rnti] = 0; g_ulNack[rnti] = 0;
//     }
//     Simulator::Schedule(Seconds(interval), &ComputeBler);
// }


void PrintIncomingJson(std::string source, std::string jsonStr) {
    NS_LOG_INFO("\033[1;33m[DEBUG " << source << "]\033[0m Content: " << jsonStr);
    
    if (jsonStr.empty()) {
        NS_LOG_WARN("!!! WARNING: JSON received is EMPTY !!!");
    }
}


// ===========================================
//    This function for debugging
// ===========================================

void InstallControlTraffic(NodeContainer ueNodes, Ptr<Node> remoteHost, Ipv4Address remoteHostAddr) {
    uint16_t ulPort = 11000; // control port (différents de Ditto)
    uint16_t dlPort = 12000;

    for (uint32_t i = 0; i < ueNodes.GetN(); ++i) {
        Ptr<Node> ue = ueNodes.Get(i);
        Ipv4Address ueAddr = ue->GetObject<Ipv4>()->GetAddress(1, 0).GetLocal();

        // --- UPLINK CONTROL (UE -> Server) 
        UdpClientHelper ulClient(remoteHostAddr, ulPort + i);
        ulClient.SetAttribute("MaxPackets", UintegerValue(4294967295U));
        ulClient.SetAttribute("Interval", TimeValue(MilliSeconds(100))); 
        ulClient.SetAttribute("PacketSize", UintegerValue(800));
        ApplicationContainer ulApp = ulClient.Install(ue);
        
        ulApp.Start(Seconds(1.0));
        ulApp.Get(0)->TraceConnectWithoutContext("Tx", MakeCallback(&TraceAppTx));


        UdpServerHelper ulServer(ulPort + i);
        ulServer.Install(remoteHost).Start(Seconds(1.0));

        // --- DOWNLINK CONTROL (Server -> UE)
        UdpClientHelper dlClient(ueAddr, dlPort + i);
        dlClient.SetAttribute("MaxPackets", UintegerValue(4294967295U));
        dlClient.SetAttribute("Interval", TimeValue(MilliSeconds(100)));
        dlClient.SetAttribute("PacketSize", UintegerValue(800));
        ApplicationContainer dlApp = dlClient.Install(remoteHost);
        dlApp.Start(Seconds(1.0));

        UdpServerHelper dlServer(dlPort + i);
        dlServer.Install(ue).Start(Seconds(1.0));

        NS_LOG_INFO("Control traffic installed for UE " << i << " (UL Port: " << ulPort+i << ", DL Port: " << dlPort+i << ")");
    }
}


// ===========================================================================
// 1. DITTO DATA HANDLER
// ===========================================================================
class DittoDataHandler {
private:
    std::map<std::string, Ptr<Application>> m_flowApps;

    struct FlowConfig
    {
        int packetSize = 0;
        double interval = 0.0;
    };

    std::map<std::string, FlowConfig> m_lastFlowConfig;

public:
    void UpdateNodeMobility(std::string id, double x, double y, double z, double speed = 0.0) {
    std::string cleanId = id;

    cleanId.erase(std::remove(cleanId.begin(), cleanId.end(), '['), cleanId.end());
    cleanId.erase(std::remove(cleanId.begin(), cleanId.end(), ']'), cleanId.end());


    if (cleanId.find("my5GNetwork:") == std::string::npos && cleanId != "server") {
        cleanId = "my5GNetwork:" + cleanId;
    }


    // --- AJOUT DU DEBUG LOG ---
    if (thingIdToNode.count(cleanId)) {
        Ptr<Node> node = thingIdToNode[cleanId];
        uint32_t nodeId = node->GetId();
        Ptr<MobilityModel> mobility = node->GetObject<MobilityModel>();
        if (mobility) {
            mobility->SetPosition(Vector3D(x, y, z));
            table_radio_5g[nodeId].currentSpeed = speed;

            // Per-update mobility console logging disabled.
            // At high synchronization frequencies this can generate
            // thousands of flushed console lines per second and prevent
            // the real-time DT from keeping pace with wall-clock time.
            // Mobility updates are still applied normally in memory.
        }
    } else {
        std::cout
            << "[NS3-MOBILITY-ERROR] received=" << id
            << " mapped=" << cleanId
            << " not found in thingIdToNode"
            << std::endl;
    }
}

    Ipv4Address GetNodeIp(Ptr<Node> node) {
        Ptr<Ipv4> ipv4 = node->GetObject<Ipv4>();
        if (ipv4->GetNInterfaces() > 1) {
            // L'interface 0 est loopback, l'interface 1 est la 5G ou le P2P
            return ipv4->GetAddress(1, 0).GetLocal();
        }
        return Ipv4Address::GetAny();
    }

    void UpdateFlowParameters(std::string flowIdFromDitto, std::string srcStr, std::string dstStr, int pSize, double flowInt, double offeredRateBps) {
    // 1. Nettoyage et mapping des IDs Ditto vers ns-3
    auto clean = [](std::string n) {
        n.erase(std::remove(n.begin(), n.end(), '['), n.end());
        n.erase(std::remove(n.begin(), n.end(), ']'), n.end());
        if (n == "server") return std::string("my5GNetwork:remoteHost");
        return std::string("my5GNetwork:" + n);
    };

    std::string sId = clean(srcStr);
    // std::cout << "sId is  " << sId << std::endl;
    std::string dId = clean(dstStr);
    // std::cout << "dId is  " << dId << std::endl;
    
    // 2. Création d'un ID interne unique pour éviter de recréer le même flux
    std::string internalFlowId = sId + "->" + dId;

    // Ignore traffic updates when the synchronized parameters
    // have not changed.
    auto previous = m_lastFlowConfig.find(internalFlowId);

    if (
        previous != m_lastFlowConfig.end() &&
        previous->second.packetSize == pSize &&
        std::abs(previous->second.interval - flowInt) < 1e-12
    )
    {
        return;
    }

    // Do not cache a flow configuration before its nodes exist.
    // Otherwise an early failed installation blocks all retries.
    if (thingIdToNode.count(sId) == 0 ||
        thingIdToNode.count(dId) == 0) {
        std::cerr << "[FLOW-MISSING-NODE] "
                  << sId << " -> " << dId << std::endl;
        return;
    }

    Ptr<Node> srcNode = thingIdToNode[sId];
    Ptr<Node> dstNode = thingIdToNode[dId];

    m_lastFlowConfig[internalFlowId] = {
        pSize,
        flowInt
    };

    std::cout << "[FLOW-CONFIG] "
              << internalFlowId
              << " size=" << pSize
              << " interval=" << flowInt
              << std::endl;

    // 3. MISE À JOUR si le flux existe déjà
    if (m_flowApps.count(internalFlowId)) {
        Ptr<Application> app = m_flowApps[internalFlowId];
        app->SetAttribute("Interval", TimeValue(Seconds(flowInt)));
        app->SetAttribute("PacketSize", UintegerValue(pSize));
        
        // Mise à jour des infos pour le SnapshotManager
        active_flows[internalFlowId].packetSize = pSize;
        active_flows[internalFlowId].interval = flowInt;
        active_flows[internalFlowId].offeredRateBps = offeredRateBps;
        
        // std::cout << "\033[1;34m[FLOW-UPDATE]\033[0m " << internalFlowId << " | Int: " << flowInt << "s" << std::endl;
    }
    // 4. INSTALLATION si c'est un nouveau flux
    else {
        // std::cout << "\033[1;32m[FLOW-INSTALL]\033[0m " << sId << " to " << dId << std::endl;

        // Attribution d'un port unique (commence à 9000)
        uint16_t port = 9000 + m_flowApps.size();

        // Installation du Serveur sur la destination
        UdpServerHelper serverHelper(port);
        ApplicationContainer serverApp = serverHelper.Install(dstNode);
        serverApp.Start(Seconds(0.01));

        // Récupération de l'IP de destination (Interface 1 = 5G ou P2P)
        Ipv4Address destIp = dstNode->GetObject<Ipv4>()->GetAddress(1, 0).GetLocal();
        // std::cout << "\n adresse de la destination est : " << destIp << std::endl;

        // Installation du Client sur la source
        UdpClientHelper clientHelper(destIp, port);
        clientHelper.SetAttribute("MaxPackets", UintegerValue(4294967295U));
        clientHelper.SetAttribute("Interval", TimeValue(Seconds(flowInt)));
        clientHelper.SetAttribute("PacketSize", UintegerValue(pSize));

        ApplicationContainer clientApps = clientHelper.Install(srcNode);
        Ptr<Application> clientPtr = clientApps.Get(0);
        
        // Démarrage immédiat (Now + 10ms)
        clientApps.Start(Seconds(Simulator::Now().GetSeconds() + 1.0));

        // Sauvegarde dans les maps globales
        m_flowApps[internalFlowId] = clientPtr;
        
        FlowInfo info;
        info.flowId = internalFlowId;
        info.srcName = srcStr;
        info.dstName = dstStr;
        info.packetSize = pSize;
        info.interval = flowInt;
        info.srcNode = srcNode;
        info.dstNode = dstNode;
        info.offeredRateBps = offeredRateBps;
        active_flows[internalFlowId] = info;
    }
}

};


DittoDataHandler g_handler; 

// ===========================================================================
// 2. DITTO LOGGER
// ===========================================================================
class DittoLogger {
public:
    void Open(std::string filename) {
        m_file.open(filename, std::ios::out | std::ios::trunc);
        m_file << "[\n";
        m_first = true;
    }
    void LogSnapshot(const Json::Value& root) {
        if (!m_file.is_open()) return;
        if (!m_first) m_file << ",\n";
        Json::StreamWriterBuilder builder;
        builder["indentation"] = "  ";
        m_file << Json::writeString(builder, root);
        m_first = false;
        m_file.flush();
    }
    void Close() {
        if (m_file.is_open()) { m_file << "\n]"; m_file.close(); }
    }
private:
    std::ofstream m_file;
    bool m_first;
};

size_t WriteCallback(void* contents, size_t size, size_t nmemb, void* userp) {
    ((std::string*)userp)->append((char*)contents, size * nmemb);
    return size * nmemb;
}

// ===========================================================================
// 3. DITTO CONTROLLER APPLICATION (UDP Signal + RAM Buffer)
// ===========================================================================
class DittoControllerApp : public Application {
public:
    // Offline sync emulation (virtual time): apply one sync message exactly as the
    // online receive path does after reassembly.
    void ApplyJson(const std::string& json) { ProcessJson(json); }
    DittoControllerApp() : m_port(5000) {}
    
    // Setup reste identique
    void Setup(uint16_t port, std::string logFile) { 
        m_port = port; 
        m_logFileName = logFile;
    }

private:
    uint16_t m_port;
    Ptr<Socket> m_socket;
    std::string m_logFileName;

    struct SnapshotBuffer
    {
        uint32_t chunkCount = 0;
        std::vector<std::string> chunks;
        std::vector<bool> received;
        double lastUpdate = 0.0;
    };

    std::map<std::string, SnapshotBuffer> m_snapshots;

    static constexpr double REASSEMBLY_TIMEOUT_S = 2.0;
    // std::string m_bufferPath = "/dev/shm/ditto_buffer.json"; 
    
    DittoLogger m_logger;       

    virtual void StartApplication() override {
        m_logger.Open(m_logFileName);

        m_socket = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
        m_socket->Bind(InetSocketAddress(Ipv4Address::GetAny(), m_port));
        m_socket->SetRecvCallback(MakeCallback(&DittoControllerApp::HandleRead, this));
        
       NS_LOG_INFO("[NS3] Ready. Waiting for UDP signals on port " << m_port << "...");
    }

    virtual void StopApplication() override {
        m_logger.Close();
        if (m_socket) m_socket->Close();
    }

    // MODIFICATION ICI : On lit le paquet, pas le fichier
    void CleanupExpiredSnapshots()
    {
        const double now = Simulator::Now().GetSeconds();

        for (auto it = m_snapshots.begin(); it != m_snapshots.end(); )
        {
            if ((now - it->second.lastUpdate) > REASSEMBLY_TIMEOUT_S)
            {
                NS_LOG_WARN(
                    "[NS3] Dropping incomplete snapshot "
                    << it->first
                    << " after reassembly timeout"
                );

                it = m_snapshots.erase(it);
            }
            else
            {
                ++it;
            }
        }
    }

    void HandleRead(Ptr<Socket> socket)
    {
        Ptr<Packet> packet;
        Address from;

        while ((packet = socket->RecvFrom(from)))
        {
            const uint32_t dataSize = packet->GetSize();

            std::vector<uint8_t> buffer(dataSize);
            packet->CopyData(
                buffer.data(),
                dataSize
            );

            std::string message(
                reinterpret_cast<char*>(buffer.data()),
                dataSize
            );

            if (message.empty())
            {
                continue;
            }

            // Expected format:
            // NDT1|snapshot_id|chunk_index|chunk_count|sim_time|payload
            if (message.rfind("NDT1|", 0) != 0)
            {
                NS_LOG_WARN(
                    "[NS3] Ignoring non-NDT1 control message"
                );
                continue;
            }

            size_t p1 = message.find('|', 5);
            size_t p2 = (p1 == std::string::npos)
                ? std::string::npos
                : message.find('|', p1 + 1);
            size_t p3 = (p2 == std::string::npos)
                ? std::string::npos
                : message.find('|', p2 + 1);
            size_t p4 = (p3 == std::string::npos)
                ? std::string::npos
                : message.find('|', p3 + 1);

            if (
                p1 == std::string::npos ||
                p2 == std::string::npos ||
                p3 == std::string::npos ||
                p4 == std::string::npos
            )
            {
                NS_LOG_WARN(
                    "[NS3] Malformed NDT1 chunk header"
                );
                continue;
            }

            const std::string snapshotId =
                message.substr(5, p1 - 5);

            const uint32_t chunkIndex =
                static_cast<uint32_t>(
                    std::stoul(
                        message.substr(
                            p1 + 1,
                            p2 - p1 - 1
                        )
                    )
                );

            const uint32_t chunkCount =
                static_cast<uint32_t>(
                    std::stoul(
                        message.substr(
                            p2 + 1,
                            p3 - p2 - 1
                        )
                    )
                );

            const std::string simTimeField =
                message.substr(
                    p3 + 1,
                    p4 - p3 - 1
                );

            const std::string chunkPayload =
                message.substr(p4 + 1);

            if (
                chunkCount == 0 ||
                chunkIndex >= chunkCount
            )
            {
                NS_LOG_WARN(
                    "[NS3] Invalid chunk metadata for snapshot "
                    << snapshotId
                );
                continue;
            }

            SnapshotBuffer& state =
                m_snapshots[snapshotId];

            if (
                state.chunkCount == 0 ||
                state.chunkCount != chunkCount
            )
            {
                state.chunkCount = chunkCount;
                state.chunks.assign(
                    chunkCount,
                    std::string()
                );
                state.received.assign(
                    chunkCount,
                    false
                );
            }

            state.lastUpdate =
                Simulator::Now().GetSeconds();

            // Duplicate chunks are harmless.
            if (!state.received[chunkIndex])
            {
                state.chunks[chunkIndex] =
                    chunkPayload;

                state.received[chunkIndex] =
                    true;
            }

            uint32_t receivedCount = 0;

            for (bool received : state.received)
            {
                if (received)
                {
                    ++receivedCount;
                }
            }

            // Verbose chunk trace disabled for dataset generation.
            /*
            std::cout
                << "[NS3-CHUNK] snapshot=" << snapshotId
                << " chunk=" << (chunkIndex + 1)
                << "/" << chunkCount
                << " bytes=" << chunkPayload.size()
                << std::endl;
            */

            if (receivedCount == chunkCount)
            {
                std::string fullJson;

                size_t totalSize = 0;
                for (const auto& chunk : state.chunks)
                {
                    totalSize += chunk.size();
                }

                fullJson.reserve(totalSize);

                for (const auto& chunk : state.chunks)
                {
                    fullJson += chunk;
                }

                // Verbose reassembly trace disabled for dataset generation.
                /*
                std::cout
                    << "[NS3-REASSEMBLY] snapshot=" << snapshotId
                    << " complete bytes=" << fullJson.size()
                    << std::endl;
                */

                m_snapshots.erase(snapshotId);

                ProcessJson(fullJson);
            }
        }

        CleanupExpiredSnapshots();
    }

    static NdtFamily ParseFamily(const Json::Value& kind, const Json::Value& params, double fallback)
    {
        NdtFamily f;
        if (!kind.isString()) { f.kind = "det"; f.p = {fallback}; return f; }
        f.kind = kind.asString();
        f.p.clear();
        if (params.isArray())
            for (const auto& v : params) f.p.push_back(v.asDouble());
        if (f.p.empty()) f.p = {fallback};
        return f;
    }

    void ProcessJson(std::string jsonStr) {
    Json::Value root;
    Json::CharReaderBuilder builder;
    std::string errors;
    std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
    if (!reader->parse(jsonStr.c_str(), jsonStr.c_str() + jsonStr.size(), &root, &errors)) return;
    if (!root.isObject()) return;
    const double recvWall = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();

    // Mobility domain: positions (zero-order hold) + PT serving gNB index "g" (D7: attach to it).
    if (root.isMember("n") && root["n"].isArray()) {
        for (const auto& node : root["n"]) {
            ndt::g_twin.OnNode(node["id"].asString(), node["x"].asDouble(), node["y"].asDouble(),
                               node.get("z", 0.0).asDouble(), node.get("speed", 0.0).asDouble(),
                               node.get("g", -1).asInt());
        }
    }
    // Traffic domain: generator model of the PT's current regime (statistical modelling, D4).
    // "m": {"it": family, "ip": [...], "st": family, "sp": [...], "ph": phase_s}
    // Legacy messages without "m" are treated as deterministic size/interval.
    if (root.isMember("f") && root["f"].isArray()) {
        for (const auto& flow : root["f"]) {
            NdtTrafficModel model;
            if (flow.isMember("m") && flow["m"].isObject()) {
                const Json::Value& m = flow["m"];
                model.interval = ParseFamily(m["it"], m["ip"], 0.1);
                model.size = ParseFamily(m["st"], m["sp"], 1000.0);
                model.phase = m.get("ph", -1.0).asDouble();
            } else {
                model.interval = ParseFamily(Json::Value("det"), Json::Value(Json::arrayValue), flow.get("i", 0.1).asDouble());
                model.size = ParseFamily(Json::Value("det"), Json::Value(Json::arrayValue), flow.get("sz", 1000).asDouble());
            }
            ndt::g_twin.OnFlow(flow["s"].asString(), flow["d"].asString(), flow.get("k", "").asString(), model);
        }
    }
    ndt::g_twin.OnMessageApplied(root, recvWall);
}
};


class SnapshotManager {
private:
    std::ofstream m_historyFile;
    std::string m_latestFile;

public:
    void Open(std::string filename) {
        // Keep the output files in the same directory as the historical
        // dt_state.json path supplied by the launcher.
        const std::size_t pos = filename.find_last_of("/\\");
        const std::string directory =
            (pos == std::string::npos) ? "" : filename.substr(0, pos + 1);

        m_latestFile = directory + "dt_state_latest.json";
        const std::string historyFile =
            directory + "dt_state_history.jsonl";

        // The history is written as JSONL: one complete snapshot per line.
        m_historyFile.open(
            historyFile,
            std::ios::out | std::ios::trunc
        );

        // Remove stale live-state files from a previous run.
        std::remove(m_latestFile.c_str());
        std::remove((m_latestFile + ".tmp").c_str());
    }

    void DoSnapshot() {
        if (!m_historyFile.is_open()) return;

        const double now = Simulator::Now().GetSeconds();

        const double snapshotWallTime =
            std::chrono::duration<double>(
                std::chrono::system_clock::now().time_since_epoch()
            ).count();

        Json::Value snapshot(Json::objectValue);

        snapshot["timestamp"] = now;
        snapshot["wall_time"] = snapshotWallTime;
        snapshot["source_sim_time"] = g_lastPtSourceSimTime;
        snapshot["source_sim_time_M"] = g_lastPtSourceSimTimeM;
        snapshot["source_sim_time_T"] = g_lastPtSourceSimTimeT;

        // ------------------------------------------------------------
        // Nodes
        // ------------------------------------------------------------
        Json::Value nodes(Json::arrayValue);

        for (auto const& [dittoId, nodePtr] : thingIdToNode) {
            if (
                dittoId.find("ue") == std::string::npos &&
                dittoId.find("gnb") == std::string::npos
            ) {
                continue;
            }

            const uint32_t nid = nodePtr->GetId();

            Ptr<MobilityModel> mob =
                nodePtr->GetObject<MobilityModel>();

            const Vector pos = mob->GetPosition();
            UeRadioTable& radio = table_radio_5g[nid];

            Json::Value node(Json::objectValue);

            node["id"] = dittoId;
            node["x"] = pos.x;
            node["y"] = pos.y;
            node["z"] = pos.z;
            node["speed"] = radio.currentSpeed;

            if (dittoId.find("ue") != std::string::npos) {
                node["serving_gnb"] = radio.servingGnb;
                node["sinr_dl"] = radio.dlSinr;
            } else {
                node["type"] = "gNB";
            }

            nodes.append(node);
        }

        snapshot["nodes"] = nodes;

        // ------------------------------------------------------------
        // Flows
        // ------------------------------------------------------------
        Json::Value flows(Json::arrayValue);

        for (auto const& [fid, flow] : active_flows) {
            const bool isDl =
                (flow.srcName.find("server") != std::string::npos);

            const uint32_t ueId =
                isDl
                    ? flow.dstNode->GetId()
                    : flow.srcNode->GetId();

            UeRadioTable& stats = table_radio_5g[ueId];

            Json::Value f(Json::objectValue);

            f["type"] = isDl ? "DL" : "UL";
            f["src"] = flow.srcName;
            f["dst"] = flow.dstName;
            f["packet_size"] = flow.packetSize;
            f["interval"] = flow.interval;
            f["offered_rate_bps"] = flow.offeredRateBps;
            f["rlc_throughput_Bps"] = stats.rlcThroughputDl;

            flows.append(f);
        }

        snapshot["flows"] = flows;

        // Compact JSON is used for both outputs.
        Json::StreamWriterBuilder builder;
        builder["indentation"] = "";
        const std::string payload =
            Json::writeString(builder, snapshot);

        // ------------------------------------------------------------
        // 1. Live state
        //
        // Write to a temporary file and atomically rename it so the
        // wall-clock collector never observes a partially written JSON.
        // ------------------------------------------------------------
        const std::string tmpFile = m_latestFile + ".tmp";

        {
            std::ofstream latest(
                tmpFile,
                std::ios::out | std::ios::trunc
            );

            if (latest.is_open()) {
                latest << payload << "\n";
                latest.close();

                if (std::rename(
                        tmpFile.c_str(),
                        m_latestFile.c_str()
                    ) != 0) {
                    NS_LOG_ERROR(
                        "Could not atomically replace "
                        << m_latestFile
                    );
                }
            }
        }

        // ------------------------------------------------------------
        // 2. Complete history
        //
        // One independent JSON object per line. The collector never
        // reads this file during execution.
        // ------------------------------------------------------------
        m_historyFile << payload << "\n";
        m_historyFile.flush();

        Simulator::Schedule(
            Seconds(g_snapshotInterval),
            &SnapshotManager::DoSnapshot,
            this
        );
    }

    void Close() {
        if (m_historyFile.is_open()) {
            m_historyFile.close();
        }
    }
};

SnapshotManager g_snapshotMgr;


/**
 * Reads the initial JSON configuration and prints exactly what it finds.
 * Uses std::set to ensure each UE/gNB is only counted ONCE.
 */
void PreParseInitialEntities(std::string filePath, std::vector<std::string>& ueList, std::vector<std::string>& gnbList) {
    std::ifstream ifs(filePath);
    if (!ifs.is_open()) {
        // std::cout << "\033[1;31m[PRE-PARSE] ERROR: Could not open " << filePath << "\033[0m" << std::endl;
        return;
    }

    Json::Value root;
    Json::CharReaderBuilder builder;
    std::string errors;
    
    std::set<std::string> uniqueUes;
    std::set<std::string> uniqueGnbs;

    if (Json::parseFromStream(builder, ifs, &root, &errors)) {
        if (root.isArray()) {
            // std::cout << "\033[1;34m[PRE-PARSE] Starting Strict JSON scan...\033[0m" << std::endl;
            
            for (const auto& item : root) {
                if (!item.isMember("thingId")) continue;
                
                std::string tid = item["thingId"].asString();

                // --- 1. STRICT UE FILTER ---
                // Must start with "my5GNetwork:ue"
                // Must NOT contain "_to_" (this filters out flows like server_to_ue)
                if (tid.find("my5GNetwork:ue") == 0 && tid.find("_to_") == std::string::npos) {
                    
                    // Verify that what follows "ue" is actually a number (to avoid "ue_template" etc)
                    // "my5GNetwork:ue" is 14 characters long
                    if (tid.length() > 14 && std::isdigit(tid[14])) {
                        if (uniqueUes.find(tid) == uniqueUes.end()) {
                            uniqueUes.insert(tid);
                            // std::cout << "  [NODE] Found Physical UE: " << tid << std::endl;
                        }
                    }
                } 
                // --- 2. STRICT GNB FILTER ---
                // Must start with "my5GNetwork:gnb"
                else if (tid.find("my5GNetwork:gnb") == 0 && tid.find("_to_") == std::string::npos) {
                    if (uniqueGnbs.find(tid) == uniqueGnbs.end()) {
                        uniqueGnbs.insert(tid);
                        // std::cout << "  [NODE] Found Physical gNB: " << tid << std::endl;
                    }
                }
                else {
                    // This is likely a flow or a remote host, we ignore it for Node Creation
                    // std::cout << "  [IGNORE] Skipping Flow/Object: " << tid << std::endl;
                }
            }
        }
    }
    ifs.close();

    ueList.assign(uniqueUes.begin(), uniqueUes.end());
    gnbList.assign(uniqueGnbs.begin(), uniqueGnbs.end());

    // std::cout << "\033[1;32m[PRE-PARSE] SUCCESS: " << ueList.size() 
    //           << " unique UE nodes and " << gnbList.size() << " gNB nodes identified.\033[0m" << std::endl;
}


// ===========================================================================
// 4. MAIN
// ===========================================================================

// ===========================================================================
// Stage-A offline replay (NDT correction): drive the DT with the exact PT inputs
// (positions + serving gNB every 20 ms, every PT packet departure) on the PT clock,
// without Ditto/CORE/real time. Isolates radio/RLC model mismatch from sync effects.
// Returns the last PT timestamp (simulation stop time).
// ===========================================================================
static void ReplayNode(std::string id, double x, double y, double z, double speed, int g)
{
    ndt::g_twin.OnNode(id, x, y, z, speed, g);
}

// ---------------------------------------------------------------------------
// Virtual-time sync emulation (D6 fallback architecture and fast dataset mode).
// Each line: {"apply_t": <DT sim time [s]>, "msg": <sync message as sent by
// omnet_core_sender_dynamic.py>}.  Messages are applied through the same
// DittoControllerApp::ProcessJson() path as online, so the DT semantics are
// identical; only the clock is virtual. Returns the last apply time + 0.5 s.
// ---------------------------------------------------------------------------
static Ptr<DittoControllerApp> g_syncEmu;
double ScheduleSyncTrace(const std::string& path)
{
    std::ifstream in(path);
    NS_ABORT_MSG_IF(!in.is_open(), "syncTrace: cannot open " << path);
    g_syncEmu = CreateObject<DittoControllerApp>();
    Json::CharReaderBuilder b;
    std::unique_ptr<Json::CharReader> r(b.newCharReader());
    std::string line;
    double last = 0.0;
    uint64_t n = 0;
    Json::StreamWriterBuilder w;
    w["indentation"] = "";
    while (std::getline(in, line))
    {
        Json::Value v;
        std::string err;
        if (line.empty() || !r->parse(line.c_str(), line.c_str() + line.size(), &v, &err)) continue;
        if (!v.isMember("apply_t") || !v.isMember("msg")) continue;
        const double t = v["apply_t"].asDouble();
        const std::string msg = Json::writeString(w, v["msg"]);
        Simulator::Schedule(Seconds(t), &DittoControllerApp::ApplyJson, g_syncEmu, msg);
        last = std::max(last, t);
        ++n;
    }
    NS_LOG_UNCOND("[NDT] syncTrace: " << n << " messages scheduled, last at " << last << " s");
    return last + 0.5;
}

double ScheduleOfflineReplay(const std::string& dir)
{
    std::ifstream state(dir + "/pt_state.jsonl");
    NS_ABORT_MSG_IF(!state.is_open(), "offlineReplay: cannot open " << dir << "/pt_state.jsonl");
    Json::CharReaderBuilder builder;
    std::unique_ptr<Json::CharReader> reader(builder.newCharReader());
    std::map<int, std::pair<std::string, std::string>> flowEnds;   // flow -> (src, dst)
    std::map<std::string, std::vector<double>> lastPos;
    std::string line;
    double lastT = 0.0;
    uint64_t scheduled = 0;
    while (std::getline(state, line)) {
        Json::Value r;
        std::string err;
        if (line.empty() || !reader->parse(line.c_str(), line.c_str() + line.size(), &r, &err)) continue;
        if (r.get("record", "").asString() == "header") {
            for (const auto& f : r["flows"])
                flowEnds[f["flow"].asInt()] = {f["src"].asString(), f["dst"].asString()};
            continue;
        }
        const double t = r["timestamp"].asDouble();
        lastT = std::max(lastT, t);
        for (const auto& n : r["nodes"]) {
            const std::string id = n["id"].asString();
            std::vector<double> pos = {n["x"].asDouble(), n["y"].asDouble(), n.get("z", 0.0).asDouble(),
                                       (double)n.get("serving_gnb_index", -1).asInt()};
            auto it = lastPos.find(id);
            if (it != lastPos.end() && it->second == pos) continue;   // unchanged: no event
            lastPos[id] = pos;
            Simulator::Schedule(Seconds(t), &ReplayNode, id, pos[0], pos[1], pos[2],
                                n.get("speed", 0.0).asDouble(), (int)pos[3]);
            scheduled++;
        }
    }
    std::ifstream ev(dir + "/pt_traffic_events.csv");
    NS_ABORT_MSG_IF(!ev.is_open(), "offlineReplay: cannot open " << dir << "/pt_traffic_events.csv");
    std::map<int, std::vector<std::pair<double, uint32_t>>> events;
    std::getline(ev, line);   // header
    while (std::getline(ev, line)) {
        if (line.size() < 3 || line[0] != 'T') continue;
        std::stringstream ss(line);
        std::string kind, t, flow, seq, bytes;
        std::getline(ss, kind, ','); std::getline(ss, t, ','); std::getline(ss, flow, ',');
        std::getline(ss, seq, ','); std::getline(ss, bytes, ',');
        events[std::stoi(flow)].push_back({std::stod(t), (uint32_t)std::stoul(bytes)});
    }
    for (auto& [k, evs] : events) {
        auto it = flowEnds.find(k);
        if (it == flowEnds.end()) continue;
        ndt::g_twin.InstallReplayFlow(it->second.first, it->second.second, evs);
    }
    NS_LOG_UNCOND("[NS3] offline replay: " << scheduled << " node updates, " << events.size()
                  << " flows, PT horizon " << lastT << " s");
    return lastT + 0.5;
}

int main(int argc, char *argv[]) {
    // Simulation duration can be selected from the launcher.
    double simTime = 1200.0;

    // --- 1. EXPLICIT DIGITAL-TWIN TOPOLOGY ---
    //
    // Static topology is configured when ns-3 starts.
    // Ditto remains responsible only for dynamic state synchronization.
    uint32_t nUes = 10;
    uint32_t nGnbs = 1;

    // Independent stochastic realization of the digital twin.
    uint64_t rngRun = 1;
    // --- NDT correction options (defaults = harmonised with the PT, see doc) ---
    bool realtime = true;                 // false: DefaultSimulatorImpl (offline replay / profiling)
    std::string offlineReplay = "";       // run dir with pt_state.jsonl + pt_traffic_events.csv (Stage A)
    std::string syncTrace = "";           // JSONL {"apply_t": s, "msg": {...}}: virtual-time sync emulation
    std::string attachPolicy = "pt";      // "pt" (D7 fix) | "closest" (legacy, A/B only)
    std::string scheduler = "OfdmaMR";    // PT uses MAXCI -> max-rate OFDMA
    std::string losCondition = "NLOS";    // PT LteRealisticChannelModel: dynamicLos=false -> NLOS
    bool fastFading = false;              // false: path loss only (PT: **.fading=false)
    bool shadowing = false;               // PT: **.shadowing=false (independent draws are irreducible)
    double channelUpdatePeriodMs = 100;   // only with fastFading (D8: 0 ms froze the channel)
    double gnbTxPowerDbm = 20.0;          // PT eNodeBTxPower
    double gnbAntennaGainDb = 18.0;       // PT antennGainEnB (Simu5G default)
    double cableLossDb = 2.0;             // PT cableLoss (Simu5G default)
    double ueAntennaGainDb = 0.0;         // PT antennaGainUe
    double ueNoiseFigureDb = 7.0;         // PT ueNoiseFigure (Simu5G default 7 dB)
    double gnbNoiseFigureDb = 5.0;        // PT bsNoiseFigure
    double snapshotInterval = 0.05;
    std::string outDir = ".";
    bool logReceived = true;

    CommandLine cmd(__FILE__);
    cmd.AddValue("realtime", "Use RealtimeSimulatorImpl (online twin)", realtime);
    cmd.AddValue("offlineReplay", "Stage-A replay of a PT run directory (implies realtime=false)", offlineReplay);
    cmd.AddValue("syncTrace", "Apply recorded/emulated sync messages at their arrival times (implies realtime=false)", syncTrace);
    cmd.AddValue("attachPolicy", "pt | closest", attachPolicy);
    cmd.AddValue("scheduler", "NrMacScheduler<NAME>, e.g. OfdmaMR, OfdmaPF, TdmaRR", scheduler);
    cmd.AddValue("losCondition", "LOS | NLOS | Default", losCondition);
    cmd.AddValue("fastFading", "Enable 3GPP fast fading (phased-array spectrum model)", fastFading);
    cmd.AddValue("shadowing", "Enable 3GPP shadowing", shadowing);
    cmd.AddValue("channelUpdatePeriodMs", "ThreeGppChannelModel::UpdatePeriod when fastFading", channelUpdatePeriodMs);
    cmd.AddValue("gnbTxPowerDbm", "gNB total TX power [dBm]", gnbTxPowerDbm);
    cmd.AddValue("gnbAntennaGainDb", "gNB antenna gain [dBi] (PT antennGainEnB)", gnbAntennaGainDb);
    cmd.AddValue("cableLossDb", "gNB cable loss [dB] (PT cableLoss)", cableLossDb);
    cmd.AddValue("ueAntennaGainDb", "UE antenna gain [dBi]", ueAntennaGainDb);
    cmd.AddValue("ueNoiseFigureDb", "UE noise figure [dB]", ueNoiseFigureDb);
    cmd.AddValue("gnbNoiseFigureDb", "gNB noise figure [dB]", gnbNoiseFigureDb);
    cmd.AddValue("snapshotInterval", "DT observation period [s]", snapshotInterval);
    cmd.AddValue("outDir", "Directory of dt_state_* outputs", outDir);
    cmd.AddValue("logReceived", "Log every applied sync message (compact JSONL)", logReceived);
    cmd.AddValue(
        "numUes",
        "Number of UE nodes in the digital twin",
        nUes
    );
    cmd.AddValue(
        "numGnbs",
        "Number of gNB nodes in the digital twin",
        nGnbs
    );
    cmd.AddValue(
        "rngRun",
        "Independent ns-3 RNG run number",
        rngRun
    );
        cmd.AddValue(
        "simTime",
        "Simulation duration in seconds",
        simTime
    );
cmd.Parse(argc, argv);

    // Fixed base seed + independent run number.
    // This gives reproducible but distinct stochastic realizations.
    RngSeedManager::SetSeed(1);
    RngSeedManager::SetRun(rngRun);

    NS_LOG_UNCOND(
        "[NS3] RNG seed=1 run=" << rngRun
    );

    std::vector<std::string> discoveredUes;
    std::vector<std::string> discoveredGnbs;

    for (uint32_t i = 0; i < nUes; ++i)
    {
        discoveredUes.push_back(
            "my5GNetwork:ue" + std::to_string(i)
        );
    }

    if (nGnbs == 1)
    {
        // Current OMNeT/Ditto identifier.
        discoveredGnbs.push_back(
            "my5GNetwork:gnb0"
        );
    }
    else
    {
        for (uint32_t i = 0; i < nGnbs; ++i)
        {
            discoveredGnbs.push_back(
                "my5GNetwork:gnb" + std::to_string(i)
            );
        }
    }

    NS_LOG_INFO(
        "[NS3] Topology configured: "
        << nUes << " UE(s), "
        << nGnbs << " gNB(s)"
    );

    if (!offlineReplay.empty() || !syncTrace.empty())
        realtime = false;
    if (realtime) {
        GlobalValue::Bind("SimulatorImplementationType", StringValue("ns3::RealtimeSimulatorImpl"));
        Config::SetDefault("ns3::RealtimeSimulatorImpl::SynchronizationMode", StringValue("BestEffort"));
    }

    // --- 2. NODE CREATION ---
    NodeContainer tapNodes, gnbNodes, ueNodes, remoteHost;
    tapNodes.Create(2); 
    gnbNodes.Create(nGnbs); 
    ueNodes.Create(nUes); 
    remoteHost.Create(1);

    // --- 3. MOBILITY SETUP ---
    MobilityHelper mobility;
    mobility.SetMobilityModel("ns3::ConstantPositionMobilityModel");
    mobility.Install(tapNodes);
    mobility.Install(gnbNodes);
    mobility.Install(ueNodes); 
    mobility.Install(remoteHost);

    // Initial positions for multi-cell validation.
    // Keep the same reference geometry as the OMNeT++/Simu5G side.
    for (uint32_t i = 0; i < nGnbs; ++i)
    {
        double x = 500.0;
        double y = 500.0;
        double z = 30.0;

        if (nGnbs == 1)
        {
            x = 500.0;
        }
        else
        {
            // Spread gNBs uniformly over the horizontal axis.
            // For nGnbs=2 -> x = 250 m and 750 m.
            const double spacing = 500.0 / static_cast<double>(nGnbs - 1);
            x = 250.0 + i * spacing;
        }

        gnbNodes.Get(i)
            ->GetObject<MobilityModel>()
            ->SetPosition(Vector(x, y, z));
    }

    // Validation UE positions:
    // first half near the left cell, second half near the right cell.
    for (uint32_t i = 0; i < nUes; ++i)
    {
        double x;
        double y;

        if (i < nUes / 2)
        {
            x = 150.0 + 25.0 * i;
            y = 450.0 + 20.0 * i;
        }
        else
        {
            uint32_t j = i - nUes / 2;
            x = 650.0 + 25.0 * j;
            y = 450.0 + 20.0 * j;
        }

        ueNodes.Get(i)
            ->GetObject<MobilityModel>()
            ->SetPosition(Vector(x, y, 1.5));
    }

    // --- 4. DITTO MAPPING ---
    for (uint32_t i = 0; i < nGnbs; ++i) thingIdToNode[discoveredGnbs[i]] = gnbNodes.Get(i);
    for (uint32_t i = 0; i < nUes; ++i) thingIdToNode[discoveredUes[i]] = ueNodes.Get(i);
    thingIdToNode["my5GNetwork:remoteHost"] = remoteHost.Get(0);

    // --- 5. CONTROL NETWORK (TAP Bridge & Ditto App) ---
    InternetStackHelper internetControl;
    internetControl.Install(tapNodes);

    CsmaHelper csma;
    csma.SetChannelAttribute("DataRate", StringValue("100Mbps"));
    csma.SetChannelAttribute("Delay", StringValue("1ms"));
    NetDeviceContainer csmaDevs = csma.Install(tapNodes);

    Ipv4AddressHelper ipv4Control;
    ipv4Control.SetBase("10.1.1.0", "255.255.255.0");
    Ipv4InterfaceContainer csmaIfaces = ipv4Control.Assign(csmaDevs);

    if (offlineReplay.empty() && syncTrace.empty()) {
        TapBridgeHelper tapBridge;
        tapBridge.SetAttribute("Mode", StringValue("UseLocal"));
        tapBridge.SetAttribute("DeviceName", StringValue("thetap"));
        tapBridge.Install(tapNodes.Get(0), csmaDevs.Get(0));

        Ptr<DittoControllerApp> dittoApp = CreateObject<DittoControllerApp>();
        dittoApp->Setup(5000, "ns3_received_history.json");
        tapNodes.Get(1)->AddApplication(dittoApp);
        dittoApp->SetStartTime(Seconds(0.1));
    }


    /*
        nouveau bloc de config
    */

    Ptr<NrPointToPointEpcHelper> epcHelper = CreateObject<NrPointToPointEpcHelper>();
    Ptr<NrHelper> nrHelper = CreateObject<NrHelper>();

    // nrHelper->SetGnbAntennaAttribute("AntennaType", StringValue("ns3::IsotropicAntennaModel"));
    // nrHelper->SetUeAntennaAttribute("AntennaType", StringValue("ns3::IsotropicAntennaModel"));
    nrHelper->SetEpcHelper(epcHelper);

    // nrHelper->SetSpectrumPropagationLossModelAttribute("Scenario", StringValue("UMa"));


    // ---- Link budget harmonised with the PT (D8). Simu5G applies constant gains:
    // SINR = Ptx - PL + G_gNB + G_UE - L_cable - (N_thermal + NF). Without the phased-array
    // spectrum model ns-3 applies no antenna gain, so the net gain is folded into the TX power.
    const double netGainDb = gnbAntennaGainDb + ueAntennaGainDb - cableLossDb;
    nrHelper->SetGnbPhyAttribute("TxPower", DoubleValue(fastFading ? gnbTxPowerDbm : gnbTxPowerDbm + netGainDb));
    // Simu5G uses the same per-RB power whatever the number of scheduled RBs:
    nrHelper->SetGnbPhyAttribute("PowerAllocationType", EnumValue(NrSpectrumValueHelper::UNIFORM_POWER_ALLOCATION_BW));
    nrHelper->SetUePhyAttribute("NoiseFigure", DoubleValue(ueNoiseFigureDb));
    nrHelper->SetGnbPhyAttribute("NoiseFigure", DoubleValue(gnbNoiseFigureDb));
    nrHelper->SetSchedulerTypeId(TypeId::LookupByName("ns3::NrMacScheduler" + scheduler));
    // 1x1 arrays: no beamforming gain (PT has none); element gains only used with fastFading
    nrHelper->SetGnbAntennaAttribute("NumRows", UintegerValue(1));
    nrHelper->SetGnbAntennaAttribute("NumColumns", UintegerValue(1));
    nrHelper->SetGnbAntennaAttribute("AntennaElement",
        PointerValue(CreateObjectWithAttributes<IsotropicAntennaModel>("Gain", DoubleValue(fastFading ? gnbAntennaGainDb - cableLossDb : 0.0))));
    nrHelper->SetUeAntennaAttribute("NumRows", UintegerValue(1));
    nrHelper->SetUeAntennaAttribute("NumColumns", UintegerValue(1));
    nrHelper->SetUeAntennaAttribute("AntennaElement",
        PointerValue(CreateObjectWithAttributes<IsotropicAntennaModel>("Gain", DoubleValue(fastFading ? ueAntennaGainDb : 0.0))));
    if (fastFading)
        Config::SetDefault("ns3::ThreeGppChannelModel::UpdatePeriod", TimeValue(MilliSeconds(channelUpdatePeriodMs)));

    // 3.5 GHz, 18 MHz, numerology 0 -> 100 RBs (PT: numBands=100, numerologyIndex=0)
    CcBwpCreator ccBwpCreator;
    CcBwpCreator::SimpleOperationBandConf bandConf(3.5e9, 18e6, 1);
    OperationBandInfo band = ccBwpCreator.CreateOperationBandContiguousCc(bandConf);
    Ptr<NrChannelHelper> channelHelper = CreateObject<NrChannelHelper>();
    channelHelper->ConfigureFactories("UMa", losCondition, "ThreeGpp");
    channelHelper->SetPathlossAttribute("ShadowingEnabled", BooleanValue(shadowing));
    channelHelper->AssignChannelsToBands({band}, fastFading
        ? (NrChannelHelper::INIT_PROPAGATION | NrChannelHelper::INIT_FADING)
        : NrChannelHelper::INIT_PROPAGATION);
    NS_LOG_UNCOND("[NS3] PHY: Ptx=" << (fastFading ? gnbTxPowerDbm : gnbTxPowerDbm + netGainDb) << " dBm, NF_UE=" << ueNoiseFigureDb
                  << " dB, LOS=" << losCondition << ", fading=" << fastFading << ", shadowing=" << shadowing
                  << ", scheduler=" << scheduler << ", attach=" << attachPolicy);

    // Installation des couches Internet (GNB, UE, RemoteHost)
    InternetStackHelper internet5G;
    internet5G.Install(gnbNodes); 
    internet5G.Install(ueNodes); 
    internet5G.Install(remoteHost);

    // Installation des terminaux 5G
    NetDeviceContainer gnbDevs = nrHelper->InstallGnbDevice(gnbNodes, CcBwpCreator::GetAllBwps({band}));
    NetDeviceContainer ueDevs = nrHelper->InstallUeDevice(ueNodes, CcBwpCreator::GetAllBwps({band}));
    
    // IP et Attachement
    epcHelper->AssignUeIpv4Address(NetDeviceContainer(ueDevs));
    // Enable only the RLC end-to-end statistics used by
    // ComputeThroughput(), avoiding the complete NR trace set.
    // Keep RLC counters cumulative during the experiment.
    // Avoid the default 0.25-second epoch resets.
    Config::SetDefault(
        "ns3::NrBearerStatsCalculator::EpochDuration",
        TimeValue(Seconds(3600.0))
    );
    nrHelper->EnableRlcE2eTraces();
    nrHelper->EnablePdcpE2eTraces();
    // D7: no attach on placeholder positions. UEs attach to the PT serving gNB when the
    // first mobility update arrives (ndt::Twin::OnNode); flows start once the DRB exists.
    // The former extra NGBR bearer had an empty TFT (matched no packet) and was removed.
    // The former ConnectSimulationTraces/ComputeThroughput/ComputeDistance are replaced by
    // ndt::Twin measurements (cumulative counters, per-TB SINR, no stdout on the hot path).
    if (g_debugMode)
        ConnectSimulationTraces(ueDevs, gnbDevs, ueNodes);
    // Simulator::Schedule(Seconds(1.4), &ComputePacketLoss, nrHelper, nGnbs, nUes);
    // Simulator::Schedule(Seconds(1.5), &ComputeBler, nrHelper, nGnbs, nUes);

    // --- 9. CORE NETWORK & INTERNET ROUTING ---
    Ptr<Node> pgw = epcHelper->GetPgwNode();
    PointToPointHelper p2p;
    p2p.SetDeviceAttribute("DataRate", StringValue("10Gbps"));
    p2p.SetChannelAttribute("Delay", StringValue("1ms"));
    NetDeviceContainer internetDevices = p2p.Install(pgw, remoteHost.Get(0));
    
    Ipv4AddressHelper ipv4Internet;
    ipv4Internet.SetBase("1.0.0.0", "255.0.0.0");
    Ipv4InterfaceContainer internetIpIfaces = ipv4Internet.Assign(internetDevices);

    // Routage statique pour le RemoteHost
    Ipv4StaticRoutingHelper ipv4RoutingHelper;
    Ptr<Ipv4StaticRouting> remoteHostStaticRouting = ipv4RoutingHelper.GetStaticRouting(remoteHost.Get(0)->GetObject<Ipv4>());
    remoteHostStaticRouting->AddNetworkRouteTo(Ipv4Address("7.0.0.0"), Ipv4Mask("255.0.0.0"), Ipv4Address("1.0.0.1"), 1);
    
    // Routage par défaut pour les UEs
    Ipv4StaticRoutingHelper staticRouting;
    for (uint32_t i = 0; i < ueNodes.GetN(); ++i) {
        Ptr<Ipv4StaticRouting> ueStaticRouting = staticRouting.GetStaticRouting(ueNodes.Get(i)->GetObject<Ipv4>());
        ueStaticRouting->SetDefaultRoute(Ipv4Address("7.0.0.1"), 1);
    }
    
    // --- 10. FINALIZATION & RUN ---
    // Fix mobilité pour tous les noeuds
    for (uint32_t i = 0; i < NodeList::GetNNodes(); ++i) {
        Ptr<Node> n = NodeList::GetNode(i);
        if (!n->GetObject<MobilityModel>()) mobility.Install(n);
    }


    // if (g_debugMode) {
    //     Simulator::Schedule(Seconds(1.0), &CheckInterfaceStatus, ueNodes.Get(0));
    //     Simulator::Schedule(Seconds(5.0), &CheckInterfaceStatus, ueNodes.Get(0));
    //     Simulator::Schedule(Seconds(10.0), &CheckInterfaceStatus, ueNodes.Get(0));
    //     Simulator::Schedule(Seconds(1.0), &CheckNeighborCache, ueNodes.Get(0));
    //     Simulator::Schedule(Seconds(5.0), &CheckNeighborCache, ueNodes.Get(0));
    //     Simulator::Schedule(Seconds(10.0), &CheckNeighborCache, ueNodes.Get(0));
    // }

    // Disabled for real-time NDT execution.
    // The complete 5G-LENA trace set creates substantial runtime overhead
    // and is not required by the NDT pipeline. The metrics used by the
    // dataset are already collected through the dedicated callbacks above.
    // Keeping these global traces disabled helps the DT follow wall-clock
    // time more closely in nominal scenarios such as SC03.
    //
    // nrHelper->EnableTraces();
    ndt::TwinConfig twinCfg;
    twinCfg.snapshotInterval = snapshotInterval;
    twinCfg.attachPolicy = attachPolicy;
    twinCfg.logReceived = logReceived;
    twinCfg.outDir = outDir;
    twinCfg.realtime = realtime;
    ndt::g_twin.Init(nrHelper, ueDevs, gnbDevs, ueNodes, gnbNodes, remoteHost.Get(0), twinCfg);
    if (!offlineReplay.empty())
        simTime = std::min(simTime, ScheduleOfflineReplay(offlineReplay));
    if (!syncTrace.empty())
        simTime = std::min(simTime, ScheduleSyncTrace(syncTrace));
    ndt::g_twin.StartSnapshots();

    std::cout << "NS3_READY_FOR_DATA" << std::endl; // Le signal magique
    NS_LOG_INFO("Simulation Starting...");
    Simulator::Stop(Seconds(simTime));
    Simulator::Run();

    ndt::g_twin.CloseFiles();
    Simulator::Destroy();
    return 0;
}

