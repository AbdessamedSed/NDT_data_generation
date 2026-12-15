// ndt-traffic.h -- DT traffic generator reproducing the PT (OMNeT++ UdpBasicApp)
// traffic families, plus exact trace replay for offline calibration.
//
// Two explicitly different modes (NDT correction for D4):
//  * MODEL  : statistical modelling. The DT draws its OWN realisations from the
//             same family and parameters as the PT's current regime (received via
//             T-sync). Realised packet sequences differ from the PT; only the
//             distribution (and, for deterministic flows, the phase) is synchronised.
//  * REPLAY : exact replay of a recorded PT packet-event trace (offline Stage-A
//             calibration only). Realised traffic is identical to the PT.
#ifndef NDT_TRAFFIC_H
#define NDT_TRAFFIC_H

#include "ns3/application.h"
#include "ns3/event-id.h"
#include "ns3/ipv4-address.h"
#include "ns3/random-variable-stream.h"
#include "ns3/socket.h"
#include "ns3/traced-callback.h"

#include <string>
#include <vector>

namespace ns3
{

// Parameters of one generator family (mirrors the OMNeT++ NED expressions used
// by the PT scenarios: constant, c+exponential(m), uniform(a,b),
// pareto_shifted(a,b,c), min(hi,max(lo,int(normal(mu,sigma))))).
struct NdtFamily
{
    std::string kind = "det";      // det | exp | uniform | pareto | normal
    std::vector<double> p{0.1};    // det:[v] exp:[shift,mean] uniform:[a,b] pareto:[shape,scale,shift] normal:[mu,sigma,lo,hi]
    bool operator==(const NdtFamily& o) const { return kind == o.kind && p == o.p; }
    double Mean() const;           // analytic mean (Pareto with shape<=1: +inf)
};

struct NdtTrafficModel
{
    NdtFamily interval;            // seconds
    NdtFamily size;                // bytes (UDP payload, as OMNeT++ messageLength)
    double phase = -1.0;           // det interval only: seconds until the next PT send, -1 = unknown
    bool operator==(const NdtTrafficModel& o) const { return interval == o.interval && size == o.size; }
};

class NdtTrafficApp : public Application
{
  public:
    static TypeId GetTypeId();
    NdtTrafficApp();
    ~NdtTrafficApp() override;

    void Setup(Ipv4Address dst, uint16_t port, uint32_t flowIndex);
    // MODEL mode: switch generator; the pending departure is re-drawn from the new model
    // (exact for memoryless/deterministic families, documented approximation otherwise).
    void SetModel(const NdtTrafficModel& m);
    // REPLAY mode: absolute DT times and sizes of every packet (offline calibration).
    void SetReplay(const std::vector<std::pair<double, uint32_t>>& events);
    int64_t AssignStreams(int64_t stream) override;

    uint64_t GetTxPackets() const { return m_txPkts; }
    uint64_t GetTxBytes() const { return m_txBytes; }
    const NdtTrafficModel& GetModel() const { return m_model; }
    bool IsReplay() const { return m_replay; }

  private:
    void StartApplication() override;
    void StopApplication() override;
    void ScheduleNext(bool fromModelChange);
    void Send();
    void SendReplay(uint32_t size);
    double Draw(const NdtFamily& f, bool isSize);
    void SendOne(uint32_t size);

    Ptr<Socket> m_socket;
    Ipv4Address m_dst;
    uint16_t m_port = 0;
    uint32_t m_flowIndex = 0;
    NdtTrafficModel m_model;
    bool m_hasModel = false;
    bool m_replay = false;
    std::vector<std::pair<double, uint32_t>> m_events;
    EventId m_sendEvent;
    Time m_lastSend = Seconds(-1);
    uint32_t m_seq = 0;
    uint64_t m_txPkts = 0;
    uint64_t m_txBytes = 0;
    Ptr<UniformRandomVariable> m_uni;
    Ptr<ExponentialRandomVariable> m_exp;
    Ptr<NormalRandomVariable> m_norm;
    TracedCallback<Ptr<const Packet>, uint32_t> m_txTrace;
};

} // namespace ns3

#endif
