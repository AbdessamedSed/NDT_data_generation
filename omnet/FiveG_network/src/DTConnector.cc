//
// DTConnector.cc -- Physical-Twin state exporter (NDT correction patch).
// See DTConnector.h for the rationale of the changes (D4, D5, D7, D11).
//
#include "DTConnector.h"

#include <algorithm>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdio>
#include <iomanip>
#include <sstream>

#include "inet/common/InitStages.h"
#include "inet/common/Simsignals.h"
#include "inet/common/packet/Packet.h"
#include "inet/applications/base/ApplicationPacket_m.h"
#include "inet/transportlayer/common/L4PortTag_m.h"

#include "simu5g/common/LteCommon.h"
#include "simu5g/common/binder/Binder.h"
#include "simu5g/stack/mac/LteMacBase.h"
#include "simu5g/stack/rlc/um/LteRlcUm.h"

using namespace omnetpp;
using namespace inet;

namespace src {

Define_Module(DTConnector);

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------
void DTConnector::writeNumber(std::ostream& os, double v)
{
    // JSON has no NaN/Inf: unavailable values are exported as null.
    if (std::isfinite(v))
        os << v;
    else
        os << "null";
}

std::string DTConnector::jsonEscape(const std::string& s)
{
    std::string out;
    out.reserve(s.size() + 8);
    for (char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': case '\r': case '\t': out += ' '; break;
            default: out += c;
        }
    }
    return out;
}

void DTConnector::pruneWindow(std::deque<std::pair<double, long>>& w, double now, double width)
{
    while (!w.empty() && w.front().first <= now - width)
        w.pop_front();
}

int DTConnector::findNodeIndexByName(const std::string& name) const
{
    for (size_t i = 0; i < hostNames.size(); ++i)
        if (hostNames[i] == name || cleanIds[i] == name)
            return (int)i;
    return -1;
}

// Map any emitting module (phy, channel model, rlc, mac ...) to the host index
// by walking up the module tree once, then caching the result (no string search
// per signal, which was O(#hosts) string scans per TTI-level signal before).
int DTConnector::hostIndexOf(cComponent *source)
{
    auto it = moduleIdToHost.find(source->getId());
    if (it != moduleIdToHost.end())
        return it->second;
    int result = -1;
    cModule *m = dynamic_cast<cModule *>(source);
    while (m && result < 0) {
        for (size_t i = 0; i < hostModules.size(); ++i)
            if (hostModules[i] == m) { result = (int)i; break; }
        m = m->getParentModule();
    }
    moduleIdToHost[source->getId()] = result;
    return result;
}

// ---------------------------------------------------------------------------
// initialization
// ---------------------------------------------------------------------------
void DTConnector::initialize(int stage)
{
    if (stage != inet::NUM_INIT_STAGES - 1)
        return;   // run once, after Simu5G/INET finished their own init stages

    exportInterval = par("exportInterval");
    historyEvery = std::max(1, (int)par("historyEvery").intValue());
    rateWindow = par("rateWindow").doubleValue();
    writeCsv = par("writeCsv").boolValue();
    nrOnlySinr = par("nrOnlySinr").boolValue();
    historyPath = par("historyFile").stdstringValue();
    latestPath = par("latestFile").stdstringValue();
    trafficTracePath = par("trafficTraceFile").stdstringValue();

    sinrDlSignal = registerSignal("rcvdSinrDl");
    sinrUlSignal = registerSignal("rcvdSinrUl");
    measuredSinrDlSignal = registerSignal("measuredSinrDl");
    measuredSinrUlSignal = registerSignal("measuredSinrUl");
    servingCellSignal = registerSignal("servingCell");
    distanceSignal = registerSignal("distance");
    macThrDlSignal = registerSignal("macThroughputDl");
    macThrUlSignal = registerSignal("macThroughputUl");
    rlcThroughputDlSignal = registerSignal("rlcThroughputDl");
    sentPacketToUpperLayerSignal = registerSignal("sentPacketToUpperLayer");
    appPacketSentSignal = inet::packetSentSignal;
    appPacketReceivedSignal = inet::packetReceivedSignal;

    binder = dynamic_cast<simu5g::Binder *>(getSimulation()->getSystemModule()->getSubmodule("binder"));

    initNodes();
    initFlows();

    cModule *sys = getSimulation()->getSystemModule();
    for (simsignal_t s : {sinrDlSignal, sinrUlSignal, measuredSinrDlSignal, measuredSinrUlSignal,
                          servingCellSignal, distanceSignal, macThrDlSignal, macThrUlSignal,
                          rlcThroughputDlSignal, sentPacketToUpperLayerSignal})
        sys->subscribe(s, this);

    historyFile.open(historyPath, std::ios::trunc);
    if (!trafficTracePath.empty()) {
        trafficTrace.open(trafficTracePath, std::ios::trunc);
        trafficTrace << "ev,t,flow,seq,bytes,delay\n";
    }
    if (writeCsv) {
        csvFile.open(std::string(getFullName()) + "_Links.csv", std::ios::trunc);
        csvFile << "timestamp,ue,x,y,z,speed,serving_gnb_index,sinr_dl_last,rlc_rx_bytes_cum\n";
    }
    {
        std::ofstream latest(latestPath, std::ios::trunc);
        latest << "{}\n";
    }

    // Static run header (first line of the history file): everything the
    // offline tools need to interpret the counters, no RNG involved.
    {
        std::ostringstream h;
        h << std::setprecision(10);
        h << "{\"record\": \"header\", \"exporter_version\": \"ndt-fix-1\", "
          << "\"export_interval_s\": " << exportInterval.dbl() << ", "
          << "\"rate_window_s\": " << rateWindow << ", "
          << "\"seed_set\": \"" << jsonEscape(opp_nulltoempty(getEnvir()->getConfig()->getConfigValue("seed-set"))) << "\", "
          << "\"flows\": [";
        for (size_t k = 0; k < flows.size(); ++k) {
            const FlowState& f = flows[k];
            if (k) h << ", ";
            h << "{\"flow\": " << k << ", \"app\": \"" << f.appPath << "\", \"type\": \"" << f.type
              << "\", \"src\": \"" << f.srcName << "\", \"dst\": \"" << f.dstName
              << "\", \"start_t\": " << f.startTime << ", \"stop_t\": " << f.stopTime
              << ", \"interval_expr\": \"" << jsonEscape(f.app->par("sendInterval").str())
              << "\", \"size_expr\": \"" << jsonEscape(f.app->par("messageLength").str()) << "\"}";
        }
        h << "], \"unattributable_flows\": " << (nameToFlow.size() < flows.size() ? "\"by-port-or-unique-dst\"" : "null") << "}";
        historyFile << h.str() << "\n";
        historyFile.flush();
    }

    // Bit-exact, action-independent trajectories require the export grid to be a
    // multiple of every mobility update interval (no extra off-grid moveAndUpdate()).
    for (size_t i = 0; i < hostModules.size(); ++i) {
        cModule *mob = getModuleByPath(mobilityModulePaths[i].c_str());
        if (mob->hasPar("updateInterval")) {
            simtime_t ui = mob->par("updateInterval");
            if (ui > SIMTIME_ZERO && exportInterval.raw() % ui.raw() != 0)
                throw cRuntimeError("DTConnector: exportInterval (%s) must be a multiple of %s.updateInterval (%s)",
                                    exportInterval.str().c_str(), mob->getFullPath().c_str(), ui.str().c_str());
        }
    }

    sampleTimer = new cMessage("dtConnectorExport");
    // Lowest priority: at equal timestamps, model events (mobility timer, apps,
    // TTIs) run first and the exporter observes a settled state. The grid is a
    // pure function of exportInterval (no action-dependent rate file anymore).
    sampleTimer->setSchedulingPriority(SHRT_MAX);
    scheduleAt(simTime() + exportInterval, sampleTimer);
}

void DTConnector::initNodes()
{
    std::string pathsStr = par("mobilityModulePaths").stdstringValue();
    cStringTokenizer tokenizer(pathsStr.c_str(), ",");
    while (tokenizer.hasMoreTokens())
        mobilityModulePaths.push_back(tokenizer.nextToken());

    const size_t n = mobilityModulePaths.size();
    for (size_t i = 0; i < n; ++i) {
        cModule *mob = getModuleByPath(mobilityModulePaths[i].c_str());
        if (!mob)
            throw cRuntimeError("DTConnector: mobility module '%s' not found", mobilityModulePaths[i].c_str());
        cModule *host = mob->getParentModule();
        mobilityModules.push_back(check_and_cast<inet::IMobility *>(mob));
        hostModules.push_back(host);
        hostNames.push_back(host->getFullName());
        std::string clean = host->getFullName();
        clean.erase(std::remove(clean.begin(), clean.end(), '['), clean.end());
        clean.erase(std::remove(clean.begin(), clean.end(), ']'), clean.end());
        cleanIds.push_back(clean);
        isGnb.push_back(std::string(host->getName()).find("gnb") != std::string::npos);
    }

    lastSinrDl.assign(n, NAN);
    lastMeasuredSinrDl.assign(n, NAN);
    lastSinrUl.assign(n, NAN);
    lastMacThrDl.assign(n, NAN);
    lastMacThrUl.assign(n, NAN);
    lastDistance.assign(n, NAN);
    lastRlcThrDlMean.assign(n, NAN);
    lastServingCell.assign(n, -1);
    sinrDlLinSum.assign(n, 0.0);
    measSinrDlLinSum.assign(n, 0.0);
    sinrDlCnt.assign(n, 0);
    measSinrDlCnt.assign(n, 0);
    rlcRxBytesCum.assign(n, 0.0);
    rlcRxPktsCum.assign(n, 0);
    ueNrMac.assign(n, nullptr);
    inboundFlows.assign(n, {});
}

void DTConnector::initFlows()
{
    // Collect every UdpBasicApp-like sender (server apps -> DL, UE apps -> UL/D2D).
    std::vector<std::pair<cModule *, int>> senders;   // (app, srcHost)
    cModule *sys = getSimulation()->getSystemModule();
    if (cModule *server = sys->getSubmodule("server")) {
        int numApps = server->hasPar("numApps") ? server->par("numApps").intValue() : 0;
        for (int k = 0; k < numApps; ++k)
            if (cModule *app = server->getSubmodule("app", k))
                if (app->hasPar("destAddresses") && app->hasPar("sendInterval"))
                    senders.push_back({app, -1});
    }
    for (size_t i = 0; i < hostModules.size(); ++i) {
        if (isGnb[i]) continue;
        cModule *host = hostModules[i];
        int numApps = host->hasPar("numApps") ? host->par("numApps").intValue() : 0;
        for (int k = 0; k < numApps; ++k) {
            cModule *app = host->getSubmodule("app", k);
            if (!app) continue;
            if (app->hasPar("destAddresses") && app->hasPar("sendInterval"))
                senders.push_back({app, (int)i});
            else if (std::string(app->getNedTypeName()).find("UdpSink") != std::string::npos) {
                sinkToHost[app->getId()] = (int)i;
                app->subscribe(appPacketReceivedSignal, this);
            }
        }
    }

    std::map<std::string, int> nameCount;
    for (auto& [app, srcHost] : senders) {
        FlowState f;
        f.app = app;
        f.appIndex = app->getIndex();
        f.appPath = std::string(app->getParentModule()->getFullName()) + "." + app->getFullName();
        f.srcHost = srcHost;
        f.srcName = srcHost < 0 ? "server" : hostNames[srcHost];
        // destAddresses / startTime / stopTime / localPort / packetName are NOT volatile:
        // reading them neither re-evaluates an expression nor consumes random numbers.
        f.dstName = app->par("destAddresses").stdstringValue();
        f.dstHost = findNodeIndexByName(f.dstName);
        f.startTime = app->par("startTime").doubleValue();
        f.stopTime = app->par("stopTime").doubleValue();
        f.localPort = app->hasPar("localPort") ? (int)app->par("localPort").intValue() : -1;
        f.packetName = app->hasPar("packetName") ? app->par("packetName").stdstringValue() : "";
        if (srcHost < 0) f.type = "DL";
        else if (f.dstName.find("server") != std::string::npos) f.type = "UL";
        else f.type = "D2D";
        nameCount[f.packetName]++;
        int idx = (int)flows.size();
        flows.push_back(f);
        txAppToFlow[app->getId()] = idx;
        app->subscribe(appPacketSentSignal, this);
    }
    for (size_t k = 0; k < flows.size(); ++k) {
        const FlowState& f = flows[k];
        if (nameCount[f.packetName] == 1)
            nameToFlow[f.packetName] = (int)k;
        if (f.dstHost >= 0) {
            inboundFlows[f.dstHost].push_back((int)k);
            if (f.localPort >= 0)
                portToFlow[{f.dstHost, f.localPort}] = (int)k;
        }
    }
    // UL flows terminate at the server sink(s): attribute them by name/port too.
    if (cModule *server = sys->getSubmodule("server")) {
        int numApps = server->hasPar("numApps") ? server->par("numApps").intValue() : 0;
        for (int k = 0; k < numApps; ++k)
            if (cModule *app = server->getSubmodule("app", k))
                if (std::string(app->getNedTypeName()).find("UdpSink") != std::string::npos) {
                    sinkToHost[app->getId()] = -2;   // server
                    app->subscribe(appPacketReceivedSignal, this);
                }
    }
}

// ---------------------------------------------------------------------------
// signal handling
// ---------------------------------------------------------------------------
void DTConnector::receiveSignal(cComponent *source, simsignal_t signalID, intval_t value, cObject *details)
{
    if (signalID == servingCellSignal) {
        int i = hostIndexOf(source);
        if (i >= 0) lastServingCell[i] = (long)value;
        return;
    }
    processIncomingSignal(source, signalID, (double)value);
}

void DTConnector::receiveSignal(cComponent *source, simsignal_t signalID, double value, cObject *details)
{
    processIncomingSignal(source, signalID, value);
}

void DTConnector::receiveSignal(cComponent *source, simsignal_t signalID, uintval_t value, cObject *details)
{
    processIncomingSignal(source, signalID, (double)value);
}

void DTConnector::receiveSignal(cComponent *source, simsignal_t signalID, cObject *obj, cObject *details)
{
    if (signalID == appPacketSentSignal) {
        auto it = txAppToFlow.find(source->getId());
        if (it != txAppToFlow.end()) onFlowTx(it->second, obj);
        return;
    }
    if (signalID == appPacketReceivedSignal) {
        auto it = sinkToHost.find(source->getId());
        if (it != sinkToHost.end()) onSinkRx(it->second, obj);
        return;
    }
    if (signalID == sentPacketToUpperLayerSignal) {
        // RLC SDU (= PDCP PDU) delivered to PDCP by a UE RLC-UM entity: exact
        // cumulative RLC goodput, independent of the export rate.
        // NOTE: LteMacBase and LtePdcpBase emit a signal with the same name
        // (MAC SDUs / PDCP SDUs); without this filter each packet is counted 3x.
        if (dynamic_cast<simu5g::LteRlcUm *>(source) == nullptr)
            return;
        cPacket *pkt = dynamic_cast<cPacket *>(obj);
        int i = hostIndexOf(source);
        if (pkt && i >= 0 && !isGnb[i]) {
            rlcRxBytesCum[i] += (double)pkt->getByteLength();
            rlcRxPktsCum[i] += 1;
        }
        return;
    }
}

void DTConnector::processIncomingSignal(cComponent *source, simsignal_t signalID, double value)
{
    int i = hostIndexOf(source);
    if (i < 0)
        return;
    if (signalID == sinrDlSignal) {
        if (nrOnlySinr && std::string(source->getName()).find("nrChannelModel") != 0)
            return;   // ignore the LTE leg if it exists
        lastSinrDl[i] = value;
        sinrDlLinSum[i] += std::pow(10.0, value / 10.0);
        sinrDlCnt[i] += 1;
    }
    else if (signalID == measuredSinrDlSignal) {
        if (nrOnlySinr && std::string(source->getName()).find("nrChannelModel") != 0)
            return;
        lastMeasuredSinrDl[i] = value;
        measSinrDlLinSum[i] += std::pow(10.0, value / 10.0);
        measSinrDlCnt[i] += 1;
    }
    else if (signalID == sinrUlSignal || signalID == measuredSinrUlSignal) lastSinrUl[i] = value;
    else if (signalID == macThrDlSignal) lastMacThrDl[i] = value;
    else if (signalID == macThrUlSignal) lastMacThrUl[i] = value;
    else if (signalID == distanceSignal) lastDistance[i] = value;
    else if (signalID == rlcThroughputDlSignal) lastRlcThrDlMean[i] = value;   // Simu5G cumulative mean (diagnostic)
}

void DTConnector::onFlowTx(int flowIdx, cObject *obj)
{
    auto *pkt = dynamic_cast<inet::Packet *>(obj);
    if (!pkt) return;
    FlowState& f = flows[flowIdx];
    const double now = simTime().dbl();
    const long bytes = (long)pkt->getByteLength();       // UDP payload (= messageLength actually drawn)
    long seq = f.txPkts;
    if (auto ap = pkt->peekAtFront<inet::ApplicationPacket>(inet::b(-1), inet::Chunk::PF_ALLOW_NULLPTR))
        seq = (long)ap->getSequenceNumber();
    f.txPkts += 1;
    f.txBytes += (double)bytes;
    f.lastTxT = now;
    f.lastTxSize = bytes;
    f.lastTxSeq = seq;
    f.txWin.emplace_back(now, bytes);
    f.txTimeBySeq[seq] = now;
    if (trafficTrace.is_open())
        trafficTrace << "T," << std::setprecision(12) << now << "," << flowIdx << "," << seq << "," << bytes << ",\n";
}

void DTConnector::onSinkRx(int host, cObject *obj)
{
    auto *pkt = dynamic_cast<inet::Packet *>(obj);
    if (!pkt) return;
    const double now = simTime().dbl();
    const long bytes = (long)pkt->getByteLength();

    // Flow attribution: unique packet name > (dst, srcPort) > unique inbound flow.
    int flowIdx = -1;
    std::string name = pkt->getName();
    size_t dash = name.rfind('-');
    if (dash != std::string::npos) {
        auto it = nameToFlow.find(name.substr(0, dash));
        if (it != nameToFlow.end()) flowIdx = it->second;
    }
    if (flowIdx < 0 && host >= 0) {
        if (auto portInd = pkt->findTag<inet::L4PortInd>()) {
            auto it = portToFlow.find({host, portInd->getSrcPort()});
            if (it != portToFlow.end()) flowIdx = it->second;
        }
        if (flowIdx < 0 && inboundFlows[host].size() == 1)
            flowIdx = inboundFlows[host][0];
    }
    if (flowIdx < 0) {
        unattributedRx++;
        return;
    }
    FlowState& f = flows[flowIdx];
    long seq = -1;
    if (auto ap = pkt->peekAtFront<inet::ApplicationPacket>(inet::b(-1), inet::Chunk::PF_ALLOW_NULLPTR))
        seq = (long)ap->getSequenceNumber();
    double delay = NAN;
    auto it = f.txTimeBySeq.find(seq);
    if (it != f.txTimeBySeq.end()) {
        delay = now - it->second;
        f.txTimeBySeq.erase(it);
    }
    else if (seq >= 0 && seq <= f.lastRxSeq) {
        f.rxDup += 1;
    }
    f.rxPkts += 1;
    f.rxBytes += (double)bytes;
    if (std::isfinite(delay)) f.delaySum += delay;
    f.lastRxT = now;
    if (seq > f.lastRxSeq) f.lastRxSeq = seq;
    f.rxWin.emplace_back(now, bytes);
    if (trafficTrace.is_open()) {
        trafficTrace << "R," << std::setprecision(12) << now << "," << flowIdx << "," << seq << "," << bytes << ",";
        if (std::isfinite(delay)) trafficTrace << delay;
        trafficTrace << "\n";
    }
}

int DTConnector::servingGnbIndex(int ueHost, long& cellIdOut)
{
    cellIdOut = -1;
    if (!ueNrMac[ueHost]) {
        cModule *nic = hostModules[ueHost]->getSubmodule("cellularNic");
        cModule *mac = nic ? (nic->getSubmodule("nrMac") ? nic->getSubmodule("nrMac") : nic->getSubmodule("mac")) : nullptr;
        ueNrMac[ueHost] = dynamic_cast<simu5g::LteMacBase *>(mac);
    }
    if (!ueNrMac[ueHost])
        return -1;
    unsigned int cellId = (unsigned int)ueNrMac[ueHost]->getMacCellId();
    cellIdOut = (long)cellId;
    if (cellId == 0 || !binder)
        return -1;
    cModule *gnb = binder->getNodeModule(simu5g::MacNodeId(cellId));
    if (!gnb)
        return -1;
    return gnb->isVector() ? gnb->getIndex() : 0;
}

// ---------------------------------------------------------------------------
// export
// ---------------------------------------------------------------------------
void DTConnector::handleMessage(cMessage *msg)
{
    if (msg != sampleTimer) {
        delete msg;
        return;
    }
    exportData();
    scheduleAt(simTime() + exportInterval, sampleTimer);   // exact fixed-point grid
}

void DTConnector::exportData()
{
    const double now = simTime().dbl();
    const double wall = std::chrono::duration<double>(std::chrono::system_clock::now().time_since_epoch()).count();

    std::ostringstream s;
    s << std::fixed << std::setprecision(9);
    s << "{\"record\": \"state\", \"export_seq\": " << exportCount
      << ", \"timestamp\": " << now
      << ", \"generated_wall_time\": " << std::setprecision(6) << wall << std::setprecision(9)
      << ", \"nodes\": [";

    bool first = true;
    for (size_t i = 0; i < hostModules.size(); ++i) {
        // Mobility updates on a 10 ms grid; the export grid (20 ms) is a multiple of it,
        // so this call never adds an off-grid moveAndUpdate() (bit-exact trajectories).
        inet::Coord pos = mobilityModules[i]->getCurrentPosition();
        if (!first) s << ", ";
        first = false;
        s << "{\"id\": \"" << cleanIds[i] << "\", ";
        if (isGnb[i]) {
            s << "\"type\": \"gnb\", \"gnb_index\": " << hostModules[i]->getIndex()
              << ", \"x\": " << pos.x << ", \"y\": " << pos.y << ", \"z\": " << pos.z << "}";
            continue;
        }
        inet::Coord vel = mobilityModules[i]->getCurrentVelocity();
        long cellId = -1;
        int gIdx = servingGnbIndex((int)i, cellId);
        s << "\"type\": \"ue\", \"serving_gnb\": \"" << (gIdx >= 0 ? "gnb" + std::to_string(gIdx) : std::string("none"))
          << "\", \"serving_gnb_index\": " << gIdx << ", \"serving_cell_id\": " << cellId
          << ", \"x\": " << pos.x << ", \"y\": " << pos.y << ", \"z\": " << pos.z
          << ", \"vx\": " << vel.x << ", \"vy\": " << vel.y << ", \"speed\": " << vel.length()
          << ", \"sinr_dl\": ";
        writeNumber(s, lastSinrDl[i]);
        s << ", \"sinr_dl_lin_sum\": " << sinrDlLinSum[i] << ", \"sinr_dl_cnt\": " << sinrDlCnt[i]
          << ", \"sinr_wb_dl\": ";
        writeNumber(s, lastMeasuredSinrDl[i]);
        s << ", \"sinr_wb_dl_lin_sum\": " << measSinrDlLinSum[i] << ", \"sinr_wb_dl_cnt\": " << measSinrDlCnt[i]
          << ", \"rlc_rx_bytes_cum\": " << rlcRxBytesCum[i] << ", \"rlc_rx_pkts_cum\": " << rlcRxPktsCum[i]
          << ", \"rlc_sdu_rx_bytes_cum\": " << rlcRxBytesCum[i]
          << "}";
        if (csvFile.is_open())
            csvFile << now << "," << cleanIds[i] << "," << pos.x << "," << pos.y << "," << pos.z << ","
                    << vel.length() << "," << gIdx << "," << lastSinrDl[i] << "," << rlcRxBytesCum[i] << "\n";
    }
    s << "], \"flows\": [";

    first = true;
    for (size_t k = 0; k < flows.size(); ++k) {
        FlowState& f = flows[k];
        pruneWindow(f.txWin, now, rateWindow);
        pruneWindow(f.rxWin, now, rateWindow);
        // bound the delay map: anything older than 30 s is counted as lost
        if (f.txTimeBySeq.size() > 4096)
            for (auto it = f.txTimeBySeq.begin(); it != f.txTimeBySeq.end(); )
                it = (it->second < now - 30.0) ? f.txTimeBySeq.erase(it) : std::next(it);

        const bool active = now >= f.startTime && (f.stopTime < 0.0 || now < f.stopTime);
        double winTxBytes = 0, winRxBytes = 0;
        for (auto& e : f.txWin) winTxBytes += (double)e.second;
        for (auto& e : f.rxWin) winRxBytes += (double)e.second;
        const double effW = std::min(rateWindow, std::max(1e-9, now - f.startTime));
        const long winTxPkts = (long)f.txWin.size();
        double meanSize = winTxPkts > 0 ? winTxBytes / winTxPkts : NAN;
        double meanIat = NAN;
        if (winTxPkts >= 2)
            meanIat = (f.txWin.back().first - f.txWin.front().first) / (double)(winTxPkts - 1);
        const double txRateBps = active || winTxPkts ? winTxBytes * 8.0 / effW : 0.0;
        const double rxRateBps = active || !f.rxWin.empty() ? winRxBytes * 8.0 / effW : 0.0;

        if (!first) s << ", ";
        first = false;
        s << "{\"flow\": " << k << ", \"app\": \"" << f.appPath << "\", \"type\": \"" << f.type
          << "\", \"src\": \"" << f.srcName << "\", \"dst\": \"" << f.dstName << "\", \"active\": " << (active ? "true" : "false")
          << ", \"tx_pkts\": " << f.txPkts << ", \"tx_bytes\": " << f.txBytes
          << ", \"rx_pkts\": " << f.rxPkts << ", \"rx_bytes\": " << f.rxBytes << ", \"rx_dup\": " << f.rxDup
          << ", \"delay_sum\": " << f.delaySum
          << ", \"last_tx_t\": " << f.lastTxT << ", \"last_tx_size\": " << f.lastTxSize << ", \"last_tx_seq\": " << f.lastTxSeq
          << ", \"last_rx_t\": " << f.lastRxT
          // Windowed, realized (measured) traffic -- not a fresh draw of the generator:
          << ", \"win_s\": " << effW << ", \"tx_rate_bps_win\": " << txRateBps << ", \"rx_rate_bps_win\": " << rxRateBps
          << ", \"win_tx_pkts\": " << winTxPkts << ", \"mean_size_win\": ";
        writeNumber(s, meanSize);
        s << ", \"mean_iat_win\": ";
        writeNumber(s, meanIat);
        // Declared generator (expression text; reading str() does not evaluate it):
        s << ", \"interval_expr\": \"" << jsonEscape(f.app->par("sendInterval").str())
          << "\", \"size_expr\": \"" << jsonEscape(f.app->par("messageLength").str()) << "\""
          // Backward-compatible fields (now measured, never sampled):
          << ", \"packet_size\": ";
        writeNumber(s, std::isfinite(meanSize) ? meanSize : (double)f.lastTxSize);
        s << ", \"interval\": ";
        writeNumber(s, meanIat);
        s << ", \"offered_rate_bps\": " << txRateBps
          << ", \"rlc_throughput_Bps\": ";
        writeNumber(s, f.dstHost >= 0 ? lastRlcThrDlMean[f.dstHost] : NAN);
        s << ", \"rlc_rx_bytes_cum\": ";
        writeNumber(s, f.dstHost >= 0 && f.type == "DL" ? rlcRxBytesCum[f.dstHost] : NAN);
        s << "}";
    }
    s << "], \"unattributed_rx\": " << unattributedRx << "}";

    const std::string snapshot = s.str();
    if (historyFile.is_open() && exportCount % historyEvery == 0) {
        historyFile << snapshot << "\n";
        historyFile.flush();
    }
    // Atomic replacement of the live file (readers never see a partial JSON).
    {
        const std::string tmp = latestPath + ".tmp";
        std::ofstream latest(tmp, std::ios::trunc);
        if (latest.is_open()) {
            latest << snapshot << "\n";
            latest.close();
            std::rename(tmp.c_str(), latestPath.c_str());
        }
    }
    if (trafficTrace.is_open() && exportCount % 50 == 0)
        trafficTrace.flush();
    exportCount++;
}

void DTConnector::finish()
{
    cancelAndDelete(sampleTimer);
    sampleTimer = nullptr;
    for (auto& f : flows) {
        recordScalar((f.appPath + ".txPkts").c_str(), f.txPkts);
        recordScalar((f.appPath + ".rxPkts").c_str(), f.rxPkts);
    }
    recordScalar("unattributedRx", unattributedRx);
    if (historyFile.is_open()) historyFile.close();
    if (trafficTrace.is_open()) trafficTrace.close();
    if (csvFile.is_open()) csvFile.close();
}

} // namespace src
