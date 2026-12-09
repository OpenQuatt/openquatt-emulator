"""Shared, trusted selection of Ubuntu HIL cases and firmware roles."""
BASE = "geheugen"
CASES = {
    BASE: ("Webbelasting en geheugen", "wifi", "pr-memory", "--seconds", "285"),
    "herstart": ("Instellingen behouden na softwareherstart", "ethernet", "restart", "--restart-case", "software"),
    "modbus": ("Modbus-uitval en herstel van HP2", "wifi", "odu-link-loss"),
    "energie-uur": ("Energiehistorie bij uurwisseling en herstart", "ethernet", "energy-boundary", "--energy-case", "hour"),
    "energie-dag": ("Energiehistorie bij dagwisseling", "ethernet", "energy-boundary", "--energy-case", "day"),
    "power-house": ("Power House-vraag en Single/Duo", "wifi", "power-house", "--power-house-climate", "mild"),
    "lowflow": ("Flowverlies tijdens defrost en herstel", "wifi", "lowflow"),
    "flow-regulation": ("Duo v1.5: PI-setpoints en PWM-overname", "wifi", "flow-regulation",
                        "--hydraulic-profile", "duo-v1.5-reference"),
    "calibrated-lowflow": ("Duo v1.5: flowverlies tijdens defrost en herstel", "wifi", "lowflow",
                           "--hydraulic-profile", "duo-v1.5-reference"),
    "stooklijn": ("Stooklijn, defrostblokkade en Duo-afbouw", "wifi", "heating-curve"),
    "https": ("HTTPS, afgebroken verbinding en herstel onder webbelasting", "ethernet", "https"),
    "ethernet-ntp": ("W5500-Ethernet en lokale tijdsynchronisatie", "ethernet", "compatibility",
                     "--ntp-epoch", "1768474320", "--seconds", "90"),
    "ethernet-failover": ("Automatische terugval van Ethernet naar Wi-Fi", "failover", "compatibility",
                          "--seconds", "180"),
}
NETWORK_CASES = ("ethernet-ntp", "ethernet-failover")
LAB_CASES = frozenset({"https"})
COSIM_SECONDS = {"power-house": 3300, "lowflow": 1100, "stooklijn": 3000, "https": 420,
                 "flow-regulation": 2700, "calibrated-lowflow": 1100}
COSIM_PROFILES = ("basis", "herstart", "netwerk", "https", "regeling", "stooklijn", "regeling-kern", "flowregeling", "flowverlies", "uitgebreid")
HOSTED_CASES = (BASE, "herstart", *NETWORK_CASES, "https", "power-house", "lowflow", "stooklijn")
PROFILES = {
    "basis": (BASE,),
    "herstart": (BASE, "herstart"),
    "modbus": (BASE, "modbus"),
    "energie": (BASE, "energie-uur", "energie-dag"),
    "regeling": (BASE, "power-house", "lowflow"),
    "https": (BASE, "https"),
    "stooklijn": (BASE, "stooklijn"),
    "regeling-kern": ("power-house", "stooklijn"),
    "flowregeling": ("flow-regulation",),
    "flowverlies": ("calibrated-lowflow",),
    "alles": (BASE, "herstart", "modbus", "energie-uur", "energie-dag", "power-house", "lowflow"),
    "netwerk": (BASE, *NETWORK_CASES),
    "uitgebreid": HOSTED_CASES,
}
PROFILE_LABELS = {"basis": "rooktest en geheugen", "herstart": "softwareherstart",
                  "netwerk": "Ethernet en Wi-Fi-terugval", "https": "HTTPS en herstel",
                  "regeling": "Power House en lowflowherstel", "stooklijn": "stooklijn",
                  "regeling-kern": "Power House en stooklijn",
                  "flowregeling": "Duo v1.5 PI-flowregeling en PWM-overname",
                  "flowverlies": "Duo v1.5 flowverlies en herstel",
                  "uitgebreid": "alle reguliere Ubuntu-proeven"}
HIL_LABELS = {"hil:" + name: name for name in COSIM_PROFILES}


def selected_profiles(selection, backend="cosim", *, hosted=True):
    if backend != "cosim":
        raise ValueError("Onbekende backend")
    selected = {part.strip() for part in selection.split(",")}
    order = COSIM_PROFILES if hosted else (*COSIM_PROFILES, "modbus", "energie", "alles")
    if not selected or not selected <= set(order):
        raise ValueError("Ongeldige HIL-profielen voor deze uitvoering.")
    if "uitgebreid" in selected and len(selected) > 1:
        raise ValueError("Kies uitgebreid afzonderlijk; dat profiel bevat alle Ubuntu-proeven.")
    return tuple(name for name in order if name in selected)


def selected_cases(selection, backend, *, hosted=True):
    profiles = selected_profiles(selection, backend, hosted=hosted)
    wanted = {key for profile in profiles for key in PROFILES[profile]}
    extra = ("flow-regulation", "calibrated-lowflow")
    order = (*HOSTED_CASES, *extra) if hosted else (*HOSTED_CASES, *extra, "modbus", "energie-uur", "energie-dag")
    return tuple(key for key in order if key in wanted)
