package src;

import inet.mobility.single.GaussMarkovMobility;

//
// D14 fix. INET 4.5.4 GaussMarkovMobility declares no initialX/initialY/initialZ
// parameters, so MobilityBase::setInitialPosition() falls back to
// getRandomPosition(): a uniform point of the whole 3-D constraint area
// (x,y in [0,1000] m and z in [0,100] m in the NDT INIs). INI lines such as
// "*.ue[12..15].mobility.initialZ = 1.5m" were silently ignored, and these UEs
// moved for the whole run at a random altitude (up to ~100 m), where Simu5G
// and ns-3 apply the 38.901 UMa height terms differently (up to 17 dB SINR gap).
// Declaring the parameters makes MobilityBase use them; the C++ class is unchanged.
//
simple NdtGaussMarkovMobility extends GaussMarkovMobility
{
    parameters:
        @class(::inet::GaussMarkovMobility);
        double initialX @unit(m) = default(uniform(this.constraintAreaMinX, this.constraintAreaMaxX));
        double initialY @unit(m) = default(uniform(this.constraintAreaMinY, this.constraintAreaMaxY));
        double initialZ @unit(m) = default(1.5m);
}
