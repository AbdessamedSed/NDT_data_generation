#ifndef __SRC_DTCONNECTOR_H_
#define __SRC_DTCONNECTOR_H_

//
// DTConnector -- Physical-Twin (OMNeT++/Simu5G) state exporter.
//
// NDT correction patch (D4, D5, D7, D11, D13 support):
//  * Never reads volatile NED parameters (messageLength, sendInterval): those
//    reads re-evaluate the expression and consume the shared RNG (D4, D5).
//    Realized traffic is measured from the UdpBasicApp 'packetSent' and
//    UdpSink 'packetReceived' signals instead (exact counters, exact event trace).
//  * Exports on a fixed simulation-time grid (exportInterval, default 20 ms),
//    with the lowest scheduling priority, independent of the RL action
//    (the /tmp/ndt_pt_sampling_hz control file is no longer read).
//  * Exports cumulative counters (bytes, packets, linear-SINR sums) so that any
//    window can be computed exactly offline by differencing two snapshots.
//  * Exports the serving gNB as a 0-based gNB index (comparable with the DT).
//
#include <omnetpp.h>
#include <inet/mobility/contract/IMobility.h>
#include <deque>
#include <fstream>
#include <map>
#include <string>
#include <unordered_map>
#include <vector>
#include "inet/common/ModuleAccess.h"

using namespace omnetpp;
using namespace inet;

namespace simu5g { class Binder; class LteMacBase; }

namespace src {

class DTConnector : public cSimpleModule, public cListener
{
  protected:
    // ------------------------------------------------------------ config
    simtime_t exportInterval;          // fixed export grid (PT simulation time)
    int historyEvery = 1;              // write every N-th snapshot to the history file
    double rateWindow = 2.0;           // [s] window of the convenience windowed rates
    bool writeCsv = false;
    bool nrOnlySinr = true;            // accept SINR only from NR channel models
    std::string historyPath;
    std::string latestPath;
    std::string trafficTracePath;

    cMessage *sampleTimer = nullptr;
    long exportCount = 0;

    // ------------------------------------------------------------ nodes
    std::vector<IMobility *> mobilityModules;
    std::vector<std::string> mobilityModulePaths;
    std::vector<std::string> hostNames;     // "ue[3]", "gnb[0]"
    std::vector<std::string> cleanIds;      // "ue3", "gnb0"
    std::vector<cModule *> hostModules;
    std::vector<bool> isGnb;
    std::vector<simu5g::LteMacBase *> ueNrMac;  // lazily resolved
    std::unordered_map<int, int> moduleIdToHost; // emitter module id -> host index (-1 none)
    simu5g::Binder *binder = nullptr;

    // ------------------------------------------------------------ signals
    simsignal_t sinrDlSignal, sinrUlSignal, measuredSinrDlSignal, measuredSinrUlSignal;
    simsignal_t servingCellSignal, distanceSignal;
    simsignal_t macThrDlSignal, macThrUlSignal;
    simsignal_t rlcThroughputDlSignal;
    simsignal_t sentPacketToUpperLayerSignal;
    simsignal_t appPacketSentSignal, appPacketReceivedSignal;

    // last values (diagnostics only)
    std::vector<double> lastSinrDl, lastMeasuredSinrDl, lastSinrUl;
    std::vector<double> lastMacThrDl, lastMacThrUl, lastDistance, lastRlcThrDlMean;
    std::vector<long> lastServingCell;

    // cumulative accumulators (exact; windows = differences of two snapshots)
    std::vector<double> sinrDlLinSum, measSinrDlLinSum;
    std::vector<long> sinrDlCnt, measSinrDlCnt;
    std::vector<double> rlcRxBytesCum;   // PDCP PDU bytes delivered by the UE RLC to PDCP
    std::vector<long> rlcRxPktsCum;

    // ------------------------------------------------------------ flows
    struct FlowState {
        int appIndex = -1;
        std::string appPath;       // e.g. "server.app[3]"
        std::string type;          // "DL" | "UL" | "D2D"
        std::string srcName, dstName;
        int dstHost = -1;          // receiving host index (UE for DL)
        int srcHost = -1;          // sending host index (UE for UL/D2D, -1 for server)
        int localPort = -1;
        std::string packetName;
        double startTime = 0, stopTime = -1;
        long txPkts = 0, rxPkts = 0, rxDup = 0;
        double txBytes = 0, rxBytes = 0, delaySum = 0;
        double lastTxT = -1, lastRxT = -1;
        long lastTxSize = 0, lastTxSeq = -1, lastRxSeq = -1;
        std::deque<std::pair<double, long>> txWin, rxWin;    // (time, bytes) within rateWindow
        std::unordered_map<long, double> txTimeBySeq;        // for exact one-way delay
        cModule *app = nullptr;
    };
    std::vector<FlowState> flows;
    std::unordered_map<int, int> txAppToFlow;          // sending app module id -> flow index
    std::unordered_map<int, int> sinkToHost;           // sink module id -> host index
    std::map<std::pair<int, int>, int> portToFlow;     // (dstHost, srcPort) -> flow
    std::map<std::string, int> nameToFlow;             // unique packetName -> flow
    std::vector<std::vector<int>> inboundFlows;        // per host
    long unattributedRx = 0;

    std::ofstream historyFile, trafficTrace, csvFile;

  protected:
    virtual int numInitStages() const override { return inet::NUM_INIT_STAGES; }
    virtual void initialize(int stage) override;
    virtual void handleMessage(cMessage *msg) override;
    virtual void finish() override;

    void initNodes();
    void initFlows();
    int hostIndexOf(cComponent *source);
    int findNodeIndexByName(const std::string& name) const;
    int servingGnbIndex(int ueHost, long& cellIdOut);

    void onFlowTx(int flowIdx, cObject *obj);
    void onSinkRx(int host, cObject *obj);
    static void pruneWindow(std::deque<std::pair<double, long>>& w, double now, double width);
    static void writeNumber(std::ostream& os, double v);
    static std::string jsonEscape(const std::string& s);

    void exportData();

  public:
    virtual void receiveSignal(cComponent *source, simsignal_t signalID, double value, cObject *details) override;
    virtual void receiveSignal(cComponent *source, simsignal_t signalID, intval_t value, cObject *details) override;
    virtual void receiveSignal(cComponent *source, simsignal_t signalID, uintval_t value, cObject *details) override;
    virtual void receiveSignal(cComponent *source, simsignal_t signalID, cObject *obj, cObject *details) override;
    void processIncomingSignal(cComponent *source, simsignal_t signalID, double value);
};

} // namespace src

#endif
