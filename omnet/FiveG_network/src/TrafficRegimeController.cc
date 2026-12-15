#include "TrafficRegimeController.h"

#include <algorithm>
#include <iomanip>

namespace src {

Define_Module(TrafficRegimeController);

void TrafficRegimeController::initialize()
{
    regimeSignal = registerSignal("trafficRegime");
    if (!par("enabled").boolValue())
        return;

    cModule *network = getSimulation()->getSystemModule();
    auto *array = check_and_cast<cValueArray *>(par("regimes").objectValue());
    for (int r = 0; r < array->size(); ++r) {
        auto *entry = check_and_cast<cValueMap *>(array->get(r).objectValue());
        Regime regime;
        regime.name = entry->get("name").stdstringValue();
        auto *apps = check_and_cast<cValueMap *>(entry->get("apps").objectValue());
        for (const auto& [appPath, fieldsValue] : apps->getFields()) {
            cModule *app = network->getModuleByPath(appPath.c_str());
            if (!app)
                throw cRuntimeError("TrafficRegimeController: no module '%s'", appPath.c_str());
            auto *fields = check_and_cast<cValueMap *>(fieldsValue.objectValue());
            for (const auto& [param, exprValue] : fields->getFields()) {
                if (!app->hasPar(param.c_str()) || !app->par(param.c_str()).isVolatile())
                    throw cRuntimeError("TrafficRegimeController: %s.%s missing or not volatile", appPath.c_str(), param.c_str());
                regime.assignments.push_back({app, param, exprValue.stdstringValue()});
            }
        }
        regimes.push_back(regime);
    }
    if (regimes.empty())
        throw cRuntimeError("TrafficRegimeController: enabled but 'regimes' is empty");

    log.open(par("logFile").stdstringValue(), std::ios::trunc);
    log << "t,regime_index,regime_name\n";

    int initial = 0;
    std::string initialName = par("initialRegime").stdstringValue();
    for (size_t r = 0; r < regimes.size(); ++r)
        if (regimes[r].name == initialName) initial = (int)r;
    apply(initial);   // at t=0, before any application starts sending

    switchTimer = new cMessage("regimeSwitch");
    scheduleAt(simTime() + drawSojourn(), switchTimer);
}

simtime_t TrafficRegimeController::drawSojourn()
{
    double s = par("sojournTime").doubleValue();   // volatile: drawn from THIS module's RNG only
    s = std::max(par("minSojourn").doubleValue(), std::min(par("maxSojourn").doubleValue(), s));
    // keep switch instants on a 1 ms grid (clean alignment with the 20 ms export grid)
    return SimTime(std::round(s * 1000.0) / 1000.0);
}

void TrafficRegimeController::apply(int r)
{
    for (const auto& a : regimes[r].assignments)
        a.app->par(a.param.c_str()).parse(a.expr.c_str());   // takes effect at the app's next draw
    current = r;
    emit(regimeSignal, (long)r);
    log << std::setprecision(12) << simTime().dbl() << "," << r << "," << regimes[r].name << "\n";
    log.flush();
}

void TrafficRegimeController::handleMessage(cMessage *msg)
{
    int next = current;
    const int n = (int)regimes.size();
    if (n > 1) {
        if (par("switching").stdstringValue() == "cyclic")
            next = (current + 1) % n;
        else {
            next = intuniform(0, n - 2);       // uniform among the other regimes
            if (next >= current) next++;
        }
    }
    apply(next);
    scheduleAt(simTime() + drawSojourn(), msg);
}

void TrafficRegimeController::finish()
{
    if (log.is_open()) log.close();
}

} // namespace src
