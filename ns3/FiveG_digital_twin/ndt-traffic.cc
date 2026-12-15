// ndt-traffic.cc -- see ndt-traffic.h
#include "ndt-traffic.h"

#include "ns3/inet-socket-address.h"
#include "ns3/log.h"
#include "ns3/packet.h"
#include "ns3/seq-ts-header.h"
#include "ns3/simulator.h"
#include "ns3/udp-socket-factory.h"

#include <cmath>
#include <limits>

namespace ns3
{

NS_LOG_COMPONENT_DEFINE("NdtTrafficApp");
NS_OBJECT_ENSURE_REGISTERED(NdtTrafficApp);

double
NdtFamily::Mean() const
{
    if (kind == "det") return p.at(0);
    if (kind == "exp") return p.at(0) + p.at(1);
    if (kind == "uniform") return 0.5 * (p.at(0) + p.at(1));
    if (kind == "pareto")
    {
        const double a = p.at(0), b = p.at(1), c = p.at(2);
        return a > 1.0 ? a * b / (a - 1.0) - c : std::numeric_limits<double>::infinity();
    }
    if (kind == "normal") return p.at(0);   // clipping ignored (|mu-lo|,|hi-mu| >> sigma in the scenarios)
    return std::numeric_limits<double>::quiet_NaN();
}

TypeId
NdtTrafficApp::GetTypeId()
{
    static TypeId tid = TypeId("ns3::NdtTrafficApp")
                            .SetParent<Application>()
                            .AddConstructor<NdtTrafficApp>()
                            .AddTraceSource("Tx",
                                            "A packet was sent (packet, flow index)",
                                            MakeTraceSourceAccessor(&NdtTrafficApp::m_txTrace),
                                            "ns3::NdtTrafficApp::TxTracedCallback");
    return tid;
}

NdtTrafficApp::NdtTrafficApp()
{
    m_uni = CreateObject<UniformRandomVariable>();
}

NdtTrafficApp::~NdtTrafficApp() = default;

void
NdtTrafficApp::Setup(Ipv4Address dst, uint16_t port, uint32_t flowIndex)
{
    m_dst = dst;
    m_port = port;
    m_flowIndex = flowIndex;
}

int64_t
NdtTrafficApp::AssignStreams(int64_t stream)
{
    m_uni->SetStream(stream);
    return 1;
}

double
NdtTrafficApp::Draw(const NdtFamily& f, bool isSize)
{
    double v = 0.0;
    if (f.kind == "det")
        v = f.p.at(0);
    else if (f.kind == "exp")
        v = f.p.at(0) - f.p.at(1) * std::log(1.0 - m_uni->GetValue(0.0, 1.0));   // shift + Exp(mean)
    else if (f.kind == "uniform")
        v = m_uni->GetValue(f.p.at(0), f.p.at(1));
    else if (f.kind == "pareto")
    {
        // OMNeT++ pareto_shifted(a, b, c) = b / u^(1/a) - c, u in (0,1]
        const double u = 1.0 - m_uni->GetValue(0.0, 1.0);
        v = f.p.at(1) / std::pow(u, 1.0 / f.p.at(0)) - f.p.at(2);
    }
    else if (f.kind == "normal")
    {
        // Box-Muller on the app's own stream; then int() and clipping as in the NED expression
        const double u1 = 1.0 - m_uni->GetValue(0.0, 1.0);
        const double u2 = m_uni->GetValue(0.0, 1.0);
        v = f.p.at(0) + f.p.at(1) * std::sqrt(-2.0 * std::log(u1)) * std::cos(2.0 * M_PI * u2);
        if (isSize) v = std::trunc(v);
        if (f.p.size() >= 4) v = std::min(f.p.at(3), std::max(f.p.at(2), v));
    }
    else
        NS_FATAL_ERROR("NdtTrafficApp: unknown family " << f.kind);
    if (isSize)
        v = std::max(12.0, std::round(v));   // SeqTsHeader needs 12 bytes (PT sizes are >= 100 B)
    else
        v = std::max(1e-6, v);
    return v;
}

void
NdtTrafficApp::SetModel(const NdtTrafficModel& m)
{
    // The PT phase of a deterministic flow is only used when the flow starts:
    // re-phasing on every T-sync would create duplicate/missing packets because the
    // phase carried by a message is already AoI seconds old.
    // A model change follows INET UdpBasicApp semantics (the PT): the departure that
    // is already scheduled keeps its time, the new regime applies from the next draw
    // (rescheduling immediately made the DT react up to one old interval earlier than
    // the PT at every regime switch: +3.5 % volume bias in the regime sweep).
    const bool changed = !m_hasModel || !(m == m_model);
    m_model = m;
    m_hasModel = true;
    m_replay = false;
    if (!m_socket || !changed)
        return;   // not started yet (StartApplication schedules) or nothing to do
    if (m_sendEvent.IsPending())
        return;
    ScheduleNext(true);
}

void
NdtTrafficApp::SetReplay(const std::vector<std::pair<double, uint32_t>>& events)
{
    m_events = events;
    m_replay = true;
}

void
NdtTrafficApp::StartApplication()
{
    m_socket = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
    m_socket->Bind();
    m_socket->Connect(InetSocketAddress(m_dst, m_port));
    if (m_replay)
    {
        const double now = Simulator::Now().GetSeconds();
        for (const auto& [t, size] : m_events)
            if (t >= now)
                Simulator::Schedule(Seconds(t - now), &NdtTrafficApp::SendReplay, this, size);
        return;
    }
    if (m_hasModel)
        ScheduleNext(true);
}

void
NdtTrafficApp::StopApplication()
{
    Simulator::Cancel(m_sendEvent);
    if (m_socket)
        m_socket->Close();
}

void
NdtTrafficApp::ScheduleNext(bool fromModelChange)
{
    Simulator::Cancel(m_sendEvent);
    const Time now = Simulator::Now();
    Time next;
    const NdtFamily& it = m_model.interval;
    if (!fromModelChange || m_lastSend < Seconds(0))
    {
        // regular renewal (or first packet): next departure one fresh interval later;
        // first packet of a deterministic flow uses the PT phase when known.
        if (m_lastSend < Seconds(0) && it.kind == "det" && m_model.phase >= 0.0)
            next = now + Seconds(m_model.phase);
        else
            next = (m_lastSend < Seconds(0) ? now : m_lastSend) + Seconds(Draw(it, false));
    }
    else if (it.kind == "det")
        next = m_model.phase >= 0.0 ? now + Seconds(m_model.phase) : m_lastSend + Seconds(it.p.at(0));
    else if (it.kind == "exp")
        // exact by memorylessness: residual of shift + Exp(mean) given the elapsed time
        next = std::max(m_lastSend + Seconds(it.p.at(0)), now) +
               Seconds(-it.p.at(1) * std::log(1.0 - m_uni->GetValue(0.0, 1.0)));
    else
        next = m_lastSend + Seconds(Draw(it, false));   // approximation at a regime switch only
    if (next < now)
        next = now;
    m_sendEvent = Simulator::Schedule(next - now, &NdtTrafficApp::Send, this);
}

void
NdtTrafficApp::SendOne(uint32_t size)
{
    SeqTsHeader hdr;
    hdr.SetSeq(m_seq++);
    Ptr<Packet> p = Create<Packet>(size - hdr.GetSerializedSize());
    p->AddHeader(hdr);
    m_socket->Send(p);
    m_txPkts++;
    m_txBytes += p->GetSize();
    m_lastSend = Simulator::Now();
    m_txTrace(p, m_flowIndex);
}

void
NdtTrafficApp::Send()
{
    SendOne(static_cast<uint32_t>(Draw(m_model.size, true)));
    ScheduleNext(false);
}

void
NdtTrafficApp::SendReplay(uint32_t size)
{
    SendOne(std::max<uint32_t>(12, size));
}

} // namespace ns3
