package src;

//
// Switches the generator expressions of selected UdpBasicApps between declared
// traffic regimes at random (or cyclic) times. Used to create traffic changes on
// the time scale of the 2 s RL decision so that the T synchronization mask has a
// measurable purpose. Draws ONLY from its own RNG (map rng-0 to a dedicated
// stream in the INI); every switch is logged to logFile (ground truth).
//
// regimes = [ {name: "LOW",  apps: {"server.app[1]": {sendInterval: "0.008s+exponential(0.092s)"},
//                                   "server.app[3]": {sendInterval: "uniform(0.06s,0.14s)", messageLength: "500B"}}},
//             {name: "HIGH", apps: {...}} ]
//
simple TrafficRegimeController
{
    parameters:
        bool enabled = default(false);
        object regimes = default([]);
        string initialRegime = default("");                  // "" = first entry
        string switching = default("markov");                // "markov" (uniform among the others) | "cyclic"
        volatile double sojournTime @unit(s) = default(exponential(6s));
        double minSojourn @unit(s) = default(2s);
        double maxSojourn @unit(s) = default(20s);
        string logFile = default("pt_traffic_regimes.csv");
        @signal[trafficRegime](type=long);
        @display("i=block/cogwheel");
}
