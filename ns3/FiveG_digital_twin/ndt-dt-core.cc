// ndt-dt-core.cc -- see ndt-dt-core.h
#include "ndt-dt-core.h"

#include "ns3/seq-ts-header.h"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <iomanip>
#include <sstream>

namespace ndt
{

Twin g_twin;

static double
WallNow()
{
    return std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();
}

// --- static trampolines (MakeBoundCallback binds the leading arguments) ---
static void
TxTrampoline(Ptr<const Packet> p, uint32_t idx)
{
    g_twin.OnTxPublic(p, idx);
}

static void
RxTrampoline(uint32_t idx, Ptr<const Packet> p)
{
    g_twin.OnRxPublic(idx, p);
}

static void
RxTbTrampoline(uint32_t ue, RxPacketTraceParams params)
{
    g_twin.OnRxTbPublic(ue, params);
}

static void
CtrlSinrTrampoline(uint32_t ue, uint16_t cellId, uint16_t rnti, double sinr, uint16_t bwpId)
{
    g_twin.OnCtrlSinrPublic(ue, cellId, rnti, sinr, bwpId);
}

static void
DrbTrampoline(uint32_t ue, uint64_t imsi, uint16_t cellId, uint16_t rnti, uint8_t lcid)
{
    g_twin.OnDrbPublic(ue, imsi, cellId, rnti, lcid);
}

static void
RrcTrampoline(uint32_t ue, uint64_t imsi, uint16_t cellId, uint16_t rnti, NrUeRrc::State o, NrUeRrc::State n)
{
    g_twin.OnRrcStatePublic(ue, imsi, cellId, rnti, o, n);
}

int
Twin::ParseIndex(const std::string& id, const std::string& prefix)
{
    std::string s = id;
    const std::string ns = "my5GNetwork:";
    if (s.rfind(ns, 0) == 0) s = s.substr(ns.size());
    s.erase(std::remove(s.begin(), s.end(), '['), s.end());
    s.erase(std::remove(s.begin(), s.end(), ']'), s.end());
    if (s.rfind(prefix, 0) != 0 || s.size() == prefix.size()) return -1;
    const std::string digits = s.substr(prefix.size());
    if (digits.find_first_not_of("0123456789") != std::string::npos) return -1;
    return std::stoi(digits);
}

void
Twin::Init(Ptr<NrHelper> nrHelper,
           const NetDeviceContainer& ueDevs,
           const NetDeviceContainer& gnbDevs,
           const NodeContainer& ueNodes,
           const NodeContainer& gnbNodes,
           Ptr<Node> remoteHost,
           const TwinConfig& cfg)
{
    m_nr = nrHelper;
    m_gnbDevs = gnbDevs;
    m_gnbNodes = gnbNodes;
    m_remoteHost = remoteHost;
    m_cfg = cfg;
    for (uint32_t i = 0; i < ueDevs.GetN(); ++i)
    {
        UeState u;
        u.node = ueNodes.Get(i);
        u.dev = ueDevs.Get(i)->GetObject<NrUeNetDevice>();
        u.imsi = u.dev->GetImsi();
        m_ues.push_back(u);
        u.dev->GetPhy(0)->GetSpectrumPhy()->TraceConnectWithoutContext(
            "RxPacketTraceUe", MakeBoundCallback(&RxTbTrampoline, i));
        u.dev->GetPhy(0)->TraceConnectWithoutContext("DlCtrlSinr", MakeBoundCallback(&CtrlSinrTrampoline, i));
        u.dev->GetRrc()->TraceConnectWithoutContext("DrbCreated", MakeBoundCallback(&DrbTrampoline, i));
        u.dev->GetRrc()->TraceConnectWithoutContext("StateTransition", MakeBoundCallback(&RrcTrampoline, i));
    }
    const std::string dir = m_cfg.outDir.empty() ? "." : m_cfg.outDir;
    m_latest = dir + "/dt_state_latest.json";
    std::remove(m_latest.c_str());
    m_history.open(dir + "/dt_state_history.jsonl", std::ios::trunc);
    m_events.open(dir + "/dt_events.log", std::ios::trunc);
    if (m_cfg.logReceived)
        m_rxLog.open(dir + "/dt_received.jsonl", std::ios::trunc);
    if (m_cfg.attachPolicy == "closest")
    {
        // legacy behaviour (D7): attaches on placeholder positions -- kept only for A/B tests
        m_nr->AttachToClosestGnb(ueDevs, gnbDevs);
        for (auto& u : m_ues) u.attached = true;
    }
    Simulator::ScheduleNow(&Twin::MarkStart, this);
}

void
Twin::MarkStart()
{
    m_wallStart = WallNow() - Simulator::Now().GetSeconds();
}

void
Twin::AttachUe(int ueIdx, int gnbIndex)
{
    if (ueIdx < 0 || ueIdx >= (int)m_ues.size() || gnbIndex < 0 || gnbIndex >= (int)m_gnbDevs.GetN())
        return;
    UeState& u = m_ues[ueIdx];
    if (u.attached)
    {
        if (u.gnbIndex >= 0 && u.gnbIndex != gnbIndex)
            m_events << std::fixed << std::setprecision(6) << Simulator::Now().GetSeconds()
                     << " SERVING_MISMATCH ue" << ueIdx << " dt_gnb=" << u.gnbIndex << " pt_gnb=" << gnbIndex << "\n";
        return;
    }
    m_nr->AttachToGnb(u.dev, m_gnbDevs.Get(gnbIndex));
    u.attached = true;
    u.gnbIndex = gnbIndex;
    m_events << std::fixed << std::setprecision(6) << Simulator::Now().GetSeconds() << " ATTACH ue" << ueIdx
             << " gnb" << gnbIndex << "\n";
}

void
Twin::OnNode(const std::string& id, double x, double y, double z, double speed, int gnbIndex)
{
    int g = ParseIndex(id, "gnb");
    if (g >= 0 && g < (int)m_gnbNodes.GetN())
    {
        m_gnbNodes.Get(g)->GetObject<MobilityModel>()->SetPosition(Vector(x, y, z));
        return;
    }
    int i = ParseIndex(id, "ue");
    if (i < 0 || i >= (int)m_ues.size())
    {
        m_events << "UNKNOWN_NODE " << id << "\n";
        return;
    }
    UeState& u = m_ues[i];
    u.node->GetObject<MobilityModel>()->SetPosition(Vector(x, y, z));   // zero-order hold
    u.speed = speed;
    if (m_cfg.attachPolicy == "pt")
        AttachUe(i, gnbIndex);   // position is set first, so the attach uses the PT geometry
}

void
Twin::OnFlow(const std::string& src, const std::string& dst, const std::string& appRef, const NdtTrafficModel& m)
{
    const std::string key = appRef.empty() ? src + "->" + dst : appRef;
    auto it = m_flowIndex.find(key);
    if (it == m_flowIndex.end())
    {
        FlowState f;
        f.key = key;
        f.srcName = src;
        f.dstName = dst;
        f.appRef = appRef;
        f.src = (src == "server") ? m_remoteHost : nullptr;
        f.dstUe = ParseIndex(dst, "ue");
        if (!f.src || f.dstUe < 0 || f.dstUe >= (int)m_ues.size())
        {
            m_events << "UNSUPPORTED_FLOW " << key << " " << src << "->" << dst << "\n";
            return;   // only DL server->UE flows exist in SC01-SC06
        }
        f.dst = m_ues[f.dstUe].node;
        f.pendingModel = m;
        f.hasPending = true;
        m_flowIndex[key] = m_flows.size();
        m_flows.push_back(f);
        TryStartFlow(key);
        return;
    }
    FlowState& f = m_flows[it->second];
    if (f.installed && f.app)
        f.app->SetModel(m);
    else
    {
        f.pendingModel = m;
        f.hasPending = true;
    }
}

void
Twin::TryStartFlow(const std::string& key)
{
    FlowState& f = m_flows[m_flowIndex[key]];
    if (f.installed || !m_ues[f.dstUe].drbReady)
        return;   // started from OnDrb() once the destination UE has a data bearer
    InstallFlow(f);
}

void
Twin::InstallFlow(FlowState& f)
{
    const uint32_t idx = m_flowIndex[f.key];
    f.port = m_nextPort++;
    UdpServerHelper sinkHelper(f.port);
    ApplicationContainer sinkApps = sinkHelper.Install(f.dst);   // starts Now (+0): relative start time
    f.sink = DynamicCast<UdpServer>(sinkApps.Get(0));
    f.sink->TraceConnectWithoutContext("Rx", MakeBoundCallback(&RxTrampoline, idx));

    Ipv4Address dstIp = f.dst->GetObject<Ipv4>()->GetAddress(1, 0).GetLocal();
    f.app = CreateObject<NdtTrafficApp>();
    f.app->Setup(dstIp, f.port, idx);
    f.app->AssignStreams(1000 + idx);
    if (!f.replay)
        f.app->SetModel(f.pendingModel);
    f.app->SetStartTime(MilliSeconds(1));   // RELATIVE to the install instant (D3 fix)
    f.app->TraceConnectWithoutContext("Tx", MakeCallback(&TxTrampoline));
    f.src->AddApplication(f.app);
    f.installed = true;
    f.hasPending = false;
    f.installTime = Simulator::Now().GetSeconds();
    m_events << std::fixed << std::setprecision(6) << f.installTime << " FLOW_INSTALL " << f.key << " port=" << f.port
             << (f.replay ? " replay" : " model=" + f.pendingModel.interval.kind + "/" + f.pendingModel.size.kind) << "\n";
}

void
Twin::InstallReplayFlow(const std::string& src, const std::string& dst,
                        const std::vector<std::pair<double, uint32_t>>& events)
{
    FlowState f;
    f.key = src + "->" + dst;
    f.srcName = src;
    f.dstName = dst;
    f.replay = true;
    f.src = m_remoteHost;
    f.dstUe = ParseIndex(dst, "ue");
    if (f.dstUe < 0 || f.dstUe >= (int)m_ues.size()) return;
    f.dst = m_ues[f.dstUe].node;
    m_flowIndex[f.key] = m_flows.size();
    m_flows.push_back(f);
    FlowState& ref = m_flows.back();
    InstallFlow(ref);
    ref.app->SetReplay(events);
}

void
Twin::OnTxPublic(Ptr<const Packet> p, uint32_t idx)
{
    if (idx >= m_flows.size()) return;
    const double now = Simulator::Now().GetSeconds();
    FlowState& f = m_flows[idx];
    if (f.firstTxTime < 0) f.firstTxTime = now;
    f.txWin.emplace_back(now, p->GetSize());
}

void
Twin::OnRxPublic(uint32_t idx, Ptr<const Packet> p)
{
    if (idx >= m_flows.size()) return;
    FlowState& f = m_flows[idx];
    const double now = Simulator::Now().GetSeconds();
    f.rxPkts++;
    f.rxBytes += p->GetSize();   // UDP payload, same definition as the PT UdpSink bytes
    SeqTsHeader hdr;
    if (p->GetSize() >= hdr.GetSerializedSize())
    {
        p->PeekHeader(hdr);
        f.delaySum += now - hdr.GetTs().GetSeconds();
    }
    f.rxWin.emplace_back(now, p->GetSize());
}

void
Twin::OnRxTbPublic(uint32_t ue, RxPacketTraceParams params)
{
    if (ue >= m_ues.size() || params.m_sinr <= 0) return;
    UeState& u = m_ues[ue];
    u.sinrLast = 10.0 * std::log10(params.m_sinr);
    u.sinrLinSum += params.m_sinr;   // linear mean over the TB's allocated RBs
    u.sinrCnt++;
    if (params.m_corrupt) u.tbCorrupt++;
}

void
Twin::OnCtrlSinrPublic(uint32_t ue, uint16_t, uint16_t, double sinr, uint16_t)
{
    if (ue >= m_ues.size() || sinr <= 0) return;
    UeState& u = m_ues[ue];
    u.wbLast = 10.0 * std::log10(sinr);
    u.wbLinSum += sinr;
    u.wbCnt++;
}

void
Twin::OnDrbPublic(uint32_t ue, uint64_t, uint16_t cellId, uint16_t rnti, uint8_t lcid)
{
    if (ue >= m_ues.size()) return;
    UeState& u = m_ues[ue];
    u.cellId = cellId;
    u.rnti = rnti;
    u.drbReady = true;
    m_events << std::fixed << std::setprecision(6) << Simulator::Now().GetSeconds() << " DRB ue" << ue
             << " cell=" << cellId << " rnti=" << rnti << " lcid=" << (int)lcid << "\n";
    for (auto& f : m_flows)
        if (!f.installed && f.dstUe == (int)ue && f.hasPending)
            InstallFlow(f);
}

void
Twin::OnRrcStatePublic(uint32_t ue, uint64_t, uint16_t cellId, uint16_t rnti, NrUeRrc::State, NrUeRrc::State n)
{
    if (ue >= m_ues.size()) return;
    if (n == NrUeRrc::CONNECTED_NORMALLY)
    {
        m_ues[ue].cellId = cellId;
        m_ues[ue].rnti = rnti;
        m_events << std::fixed << std::setprecision(6) << Simulator::Now().GetSeconds() << " CONNECTED ue" << ue
                 << " cell=" << cellId << " rnti=" << rnti << "\n";
    }
}

void
Twin::OnMessageApplied(const Json::Value& root, double recvWall)
{
    const double now = Simulator::Now().GetSeconds();
    if (root.isMember("t")) lastSrc = root["t"].asDouble();
    const bool hasN = root.isMember("n") && root["n"].isArray() && !root["n"].empty();
    const bool hasF = root.isMember("f") && root["f"].isArray() && !root["f"].empty();
    if (hasN && root.isMember("t_M") && root["t_M"].isNumeric() && root["t_M"].asDouble() > lastSrcM)
    {
        lastSrcM = root["t_M"].asDouble();
        appliedWallM = recvWall;
        appliedSimM = now;
    }
    if (hasF && root.isMember("t_T") && root["t_T"].isNumeric() && root["t_T"].asDouble() > lastSrcT)
    {
        lastSrcT = root["t_T"].asDouble();
        appliedWallT = recvWall;
        appliedSimT = now;
    }
    if (m_rxLog.is_open())
    {
        m_rxLog << std::fixed << std::setprecision(6) << "{\"dt_time\": " << now << ", \"recv_wall\": " << recvWall
                << ", \"t\": " << lastSrc << ", \"t_M\": " << (root.isMember("t_M") ? root["t_M"].asDouble() : -1.0)
                << ", \"t_T\": " << (root.isMember("t_T") ? root["t_T"].asDouble() : -1.0)
                << ", \"seq\": " << (root.isMember("seq") ? root["seq"].asInt64() : -1)
                << ", \"mask\": \"" << (root.isMember("mask") ? root["mask"].asString() : "") << "\"}\n";
    }
}

void
Twin::Prune(std::deque<std::pair<double, uint32_t>>& w, double now, double width)
{
    while (!w.empty() && w.front().first <= now - width)
        w.pop_front();
}

void
Twin::StartSnapshots()
{
    Simulator::Schedule(Seconds(m_cfg.snapshotInterval), &Twin::Snapshot, this);
}

void
Twin::Snapshot()
{
    const double now = Simulator::Now().GetSeconds();
    const double wall = WallNow();
    Ptr<NrBearerStatsCalculator> rlc = m_nr->GetRlcStatsCalculator();
    Ptr<NrBearerStatsCalculator> pdcp = m_nr->GetPdcpStatsCalculator();

    std::ostringstream s;
    s << std::fixed << std::setprecision(9);
    s << "{\"record\": \"state\", \"timestamp\": " << now << ", \"wall_time\": " << std::setprecision(6) << wall
      << ", \"rt_lag_s\": ";
    if (m_cfg.realtime && std::isfinite(m_wallStart)) s << (wall - m_wallStart) - now; else s << "null";
    s << std::setprecision(9)
      << ", \"source_sim_time\": " << lastSrc << ", \"source_sim_time_M\": " << lastSrcM
      << ", \"source_sim_time_T\": " << lastSrcT << ", \"applied_wall_M\": ";
    if (std::isfinite(appliedWallM)) s << std::setprecision(6) << appliedWallM << std::setprecision(9); else s << "null";
    s << ", \"applied_wall_T\": ";
    if (std::isfinite(appliedWallT)) s << std::setprecision(6) << appliedWallT << std::setprecision(9); else s << "null";
    s << ", \"applied_t_M\": ";
    if (std::isfinite(appliedSimM)) s << appliedSimM; else s << "null";
    s << ", \"applied_t_T\": ";
    if (std::isfinite(appliedSimT)) s << appliedSimT; else s << "null";
    s << ", \"nodes\": [";
    bool first = true;
    for (uint32_t g = 0; g < m_gnbNodes.GetN(); ++g)
    {
        Vector p = m_gnbNodes.Get(g)->GetObject<MobilityModel>()->GetPosition();
        s << (first ? "" : ", ") << "{\"id\": \"gnb" << g << "\", \"type\": \"gnb\", \"gnb_index\": " << g
          << ", \"x\": " << p.x << ", \"y\": " << p.y << ", \"z\": " << p.z << "}";
        first = false;
    }
    for (uint32_t i = 0; i < m_ues.size(); ++i)
    {
        UeState& u = m_ues[i];
        Vector p = u.node->GetObject<MobilityModel>()->GetPosition();
        uint64_t rlcRx = 0, pdcpRx = 0;
        for (uint8_t lcid = 3; lcid <= 10; ++lcid)   // DRBs only (LCID 0-2 are SRBs)
        {
            if (rlc) rlcRx += rlc->GetDlRxData(u.imsi, lcid);
            if (pdcp) pdcpRx += pdcp->GetDlRxData(u.imsi, lcid);
        }
        s << ", {\"id\": \"ue" << i << "\", \"type\": \"ue\", \"serving_gnb\": \""
          << (u.attached && u.gnbIndex >= 0 ? "gnb" + std::to_string(u.gnbIndex) : std::string("none"))
          << "\", \"serving_gnb_index\": " << (u.attached ? u.gnbIndex : -1) << ", \"cell_id\": " << u.cellId
          << ", \"drb_ready\": " << (u.drbReady ? "true" : "false") << ", \"x\": " << p.x << ", \"y\": " << p.y
          << ", \"z\": " << p.z << ", \"speed\": " << u.speed << ", \"sinr_dl\": ";
        if (std::isfinite(u.sinrLast)) s << u.sinrLast; else s << "null";
        s << ", \"sinr_dl_lin_sum\": " << u.sinrLinSum << ", \"sinr_dl_cnt\": " << u.sinrCnt
          << ", \"tb_corrupt\": " << u.tbCorrupt << ", \"sinr_wb_dl\": ";
        if (std::isfinite(u.wbLast)) s << u.wbLast; else s << "null";
        s << ", \"sinr_wb_dl_lin_sum\": " << u.wbLinSum << ", \"sinr_wb_dl_cnt\": " << u.wbCnt
          << ", \"rlc_rx_bytes_cum\": " << rlcRx << ", \"pdcp_rx_bytes_cum\": " << pdcpRx
          // common PT/DT boundary = RLC SDU (= PDCP PDU) bytes delivered to PDCP
          << ", \"rlc_sdu_rx_bytes_cum\": " << pdcpRx << "}";
    }
    s << "], \"flows\": [";
    for (uint32_t k = 0; k < m_flows.size(); ++k)
    {
        FlowState& f = m_flows[k];
        Prune(f.txWin, now, m_cfg.rateWindow);
        Prune(f.rxWin, now, m_cfg.rateWindow);
        double txB = 0, rxB = 0;
        for (auto& e : f.txWin) txB += e.second;
        for (auto& e : f.rxWin) rxB += e.second;
        const double w = f.installed ? std::min(m_cfg.rateWindow, std::max(1e-9, now - f.installTime)) : m_cfg.rateWindow;
        const NdtTrafficModel& m = f.installed && f.app ? f.app->GetModel() : f.pendingModel;
        const UeState& u = m_ues[f.dstUe];
        uint64_t rlcRx = 0;
        if (rlc)
            for (uint8_t lcid = 3; lcid <= 10; ++lcid) rlcRx += rlc->GetDlRxData(u.imsi, lcid);
        // Measured window statistics: same definition as the PT exporter
        // (packet_size / interval / offered_rate_bps are realised values).
        double measS = NAN, measI = NAN;
        if (!f.txWin.empty())
        {
            measS = txB / f.txWin.size();
            if (f.txWin.size() >= 2)
                measI = (f.txWin.back().first - f.txWin.front().first) / (f.txWin.size() - 1);
        }
        // Configured statistical model (null in replay mode).
        const double meanI = f.replay ? NAN : m.interval.Mean();
        const double meanS = f.replay ? NAN : m.size.Mean();
        s << (k ? ", " : "") << "{\"flow\": \"" << f.key << "\", \"app\": \"" << f.appRef << "\", \"type\": \"DL\", \"src\": \""
          << f.srcName << "\", \"dst\": \"" << f.dstName << "\", \"installed\": " << (f.installed ? "true" : "false")
          << ", \"mode\": \"" << (f.replay ? "replay" : "model") << "\", \"interval_family\": \"" << m.interval.kind
          << "\", \"size_family\": \"" << m.size.kind << "\", \"tx_pkts\": " << (f.app ? f.app->GetTxPackets() : 0)
          << ", \"tx_bytes\": " << (f.app ? f.app->GetTxBytes() : 0) << ", \"rx_pkts\": " << f.rxPkts
          << ", \"rx_bytes\": " << f.rxBytes << ", \"delay_sum\": " << f.delaySum << ", \"win_s\": " << w
          << ", \"tx_rate_bps_win\": " << txB * 8.0 / w << ", \"rx_rate_bps_win\": " << rxB * 8.0 / w
          << ", \"win_tx_pkts\": " << f.txWin.size() << ", \"packet_size\": ";
        if (std::isfinite(measS)) s << measS; else s << "null";
        s << ", \"interval\": ";
        if (std::isfinite(measI)) s << measI; else s << "null";
        s << ", \"offered_rate_bps\": " << txB * 8.0 / w << ", \"model_size_mean\": ";
        if (std::isfinite(meanS)) s << meanS; else s << "null";
        s << ", \"model_interval_mean\": ";
        if (std::isfinite(meanI)) s << meanI; else s << "null";
        s << ", \"model_rate_bps\": ";
        if (std::isfinite(meanI) && meanI > 0 && std::isfinite(meanS)) s << meanS * 8.0 / meanI; else s << "null";
        s << ", \"rlc_rx_bytes_cum\": " << rlcRx << ", \"rlc_throughput_Bps\": null}";
    }
    s << "]}";
    const std::string payload = s.str();
    {
        const std::string tmp = m_latest + ".tmp";
        std::ofstream latest(tmp, std::ios::trunc);
        latest << payload << "\n";
        latest.close();
        std::rename(tmp.c_str(), m_latest.c_str());
    }
    m_history << payload << "\n";
    static int counter = 0;
    if (++counter % 20 == 0)   // flush ~1 Hz at 20 Hz snapshots (no per-line flush on the hot path)
    {
        m_history.flush();
        m_events.flush();
        if (m_rxLog.is_open()) m_rxLog.flush();
    }
    Simulator::Schedule(Seconds(m_cfg.snapshotInterval), &Twin::Snapshot, this);
}

void
Twin::CloseFiles()
{
    if (m_history.is_open()) m_history.close();
    if (m_events.is_open()) m_events.close();
    if (m_rxLog.is_open()) m_rxLog.close();
}

} // namespace ndt
