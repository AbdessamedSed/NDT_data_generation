// ndt-dt-core.h -- DT-side state, measurement and actuation (NDT correction patch).
//
// Replaces: AttachToClosestGnb on placeholder positions (D7), UdpClient CBR flows
// started at 2*Now+1 s (D3, D4), cumulative RLC throughput (D1, D2), DlDataSinr over
// all RBs from a frozen channel (D8), stdout-heavy tracing (D6).
#ifndef NDT_DT_CORE_H
#define NDT_DT_CORE_H

#include "ndt-traffic.h"

#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/network-module.h"
#include "ns3/nr-module.h"
#include "ns3/applications-module.h"
#include "json/json.h"

#include <deque>
#include <fstream>
#include <map>
#include <string>
#include <vector>

namespace ndt
{
using namespace ns3;

struct TwinConfig
{
    double snapshotInterval = 0.05;   // [s] DT observation period (20 Hz)
    double rateWindow = 2.0;          // [s] window of the convenience rates
    std::string attachPolicy = "pt";  // "pt": attach to the PT serving gNB; "closest": legacy
    bool logReceived = true;          // compact JSONL log of every applied sync message
    std::string outDir = ".";
    bool realtime = true;             // false: offline replay -> rt_lag_s is meaningless (null)
};

struct UeState
{
    Ptr<Node> node;
    Ptr<NrUeNetDevice> dev;
    uint64_t imsi = 0;
    int gnbIndex = -1;          // PT serving gNB (0-based) used for the attach
    bool attached = false;
    bool drbReady = false;      // a data radio bearer exists -> flows may start
    uint16_t cellId = 0, rnti = 0;
    double speed = 0.0;
    double sinrLast = NAN;      // dB, last DL data TB (RxPacketTraceUe, linear mean over its RBs)
    double sinrLinSum = 0.0;
    uint64_t sinrCnt = 0;
    uint64_t tbCorrupt = 0;
    double wbLast = NAN;        // dB, DL CTRL SINR (wideband, every slot)
    double wbLinSum = 0.0;
    uint64_t wbCnt = 0;
};

struct FlowState
{
    std::string key, srcName, dstName, appRef;
    Ptr<Node> src, dst;
    int dstUe = -1;
    uint16_t port = 0;
    Ptr<NdtTrafficApp> app;
    Ptr<UdpServer> sink;
    NdtTrafficModel pendingModel;
    bool hasPending = false;
    bool installed = false;
    bool replay = false;
    double installTime = -1, firstTxTime = -1;
    uint64_t rxPkts = 0, rxBytes = 0;
    double delaySum = 0.0;
    std::deque<std::pair<double, uint32_t>> txWin, rxWin;
};

class Twin
{
  public:
    void Init(Ptr<NrHelper> nrHelper,
              const NetDeviceContainer& ueDevs,
              const NetDeviceContainer& gnbDevs,
              const NodeContainer& ueNodes,
              const NodeContainer& gnbNodes,
              Ptr<Node> remoteHost,
              const TwinConfig& cfg);

    // --- actuation (called for every applied sync message) ---
    void OnNode(const std::string& id, double x, double y, double z, double speed, int gnbIndex);
    void OnFlow(const std::string& src, const std::string& dst, const std::string& appRef, const NdtTrafficModel& m);
    void OnMessageApplied(const Json::Value& root, double recvWall);
    void InstallReplayFlow(const std::string& src, const std::string& dst,
                           const std::vector<std::pair<double, uint32_t>>& events);
    void AttachUe(int ueIdx, int gnbIndex);

    // --- observation ---
    void StartSnapshots();
    void CloseFiles();

    // PT source times of the last applied update, per domain (AoI bookkeeping)
    double lastSrc = -1, lastSrcM = -1, lastSrcT = -1;
    double appliedWallM = NAN, appliedWallT = NAN;
    double appliedSimM = NAN, appliedSimT = NAN;   // DT sim time at which the last fresh M/T was applied

    static int ParseIndex(const std::string& id, const std::string& prefix);

    // trace entry points (public so that free-function trampolines can bind arguments)
    void OnTxPublic(Ptr<const Packet> p, uint32_t flowIdx);
    void OnRxPublic(uint32_t flowIdx, Ptr<const Packet> p);
    void OnRxTbPublic(uint32_t ueIdx, RxPacketTraceParams params);
    void OnCtrlSinrPublic(uint32_t ueIdx, uint16_t cellId, uint16_t rnti, double sinr, uint16_t bwpId);
    void OnDrbPublic(uint32_t ueIdx, uint64_t imsi, uint16_t cellId, uint16_t rnti, uint8_t lcid);
    void OnRrcStatePublic(uint32_t ueIdx, uint64_t imsi, uint16_t cellId, uint16_t rnti,
                          NrUeRrc::State oldState, NrUeRrc::State newState);

  private:
    void Snapshot();
    void MarkStart();
    void TryStartFlow(const std::string& key);
    void InstallFlow(FlowState& f);
    static void Prune(std::deque<std::pair<double, uint32_t>>& w, double now, double width);

    Ptr<NrHelper> m_nr;
    NetDeviceContainer m_gnbDevs;
    NodeContainer m_gnbNodes;
    Ptr<Node> m_remoteHost;
    TwinConfig m_cfg;
    std::vector<UeState> m_ues;
    std::vector<FlowState> m_flows;
    std::map<std::string, uint32_t> m_flowIndex;
    uint16_t m_nextPort = 9000;
    double m_wallStart = NAN;
    std::ofstream m_history, m_rxLog, m_events;
    std::string m_latest;
};

extern Twin g_twin;

} // namespace ndt

#endif
