package src;

//
// Physical-twin state exporter (NDT correction patch, see DTConnector.h).
//
simple DTConnector
{
    parameters:
        int numMobilityModules = default(0);          // kept for INI compatibility (unused)
        string mobilityModulePaths;                   // "ue[0].mobility,...,gnb[0].mobility"
        double samplingInterval @unit(s) = default(0.02s);  // DEPRECATED: ignored (export grid is fixed)
        double exportInterval @unit(s) = default(20ms);     // must be a multiple of **.mobility.updateInterval
        int historyEvery = default(1);                // 1 = every snapshot goes to historyFile
        double rateWindow @unit(s) = default(2s);     // window of tx/rx_rate_bps_win (convenience only)
        bool writeCsv = default(false);
        bool nrOnlySinr = default(true);              // ignore SINR emitted by an LTE leg
        string historyFile = default("pt_state.jsonl");
        string latestFile = default("network_state_latest.json");
        string trafficTraceFile = default("pt_traffic_events.csv");   // "" disables the exact packet trace
}
