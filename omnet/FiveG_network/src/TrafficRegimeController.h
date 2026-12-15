#ifndef __SRC_TRAFFICREGIMECONTROLLER_H_
#define __SRC_TRAFFICREGIMECONTROLLER_H_

#include <omnetpp.h>
#include <fstream>
#include <string>
#include <vector>

using namespace omnetpp;

namespace src {

class TrafficRegimeController : public cSimpleModule
{
  protected:
    struct Assignment { cModule *app; std::string param; std::string expr; };
    struct Regime { std::string name; std::vector<Assignment> assignments; };
    std::vector<Regime> regimes;
    int current = -1;
    cMessage *switchTimer = nullptr;
    simsignal_t regimeSignal;
    std::ofstream log;

    virtual void initialize() override;
    virtual void handleMessage(cMessage *msg) override;
    virtual void finish() override;
    void apply(int r);
    simtime_t drawSojourn();

  public:
    virtual ~TrafficRegimeController() { cancelAndDelete(switchTimer); }
    int getCurrentRegime() const { return current; }
    const char *getCurrentRegimeName() const { return current >= 0 ? regimes[current].name.c_str() : ""; }
};

} // namespace src

#endif
