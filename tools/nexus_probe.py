"""Inventory candidate NEXUS entry points without loading vendor binaries."""
import argparse
import json
import subprocess


GROUPS = {
    "initialization": ("NEXUS_Platform_Init", "NEXUS_Platform_Uninit",
                       "NxClient_Connect", "NxClient_Join"),
    "capabilities": ("NEXUS_Platform_GetConfiguration",),
    "tuner": ("NEXUS_Frontend_GetDefaultSettings", "NEXUS_Frontend_GetStatus"),
    "hdmi": ("NEXUS_Display_Open", "NEXUS_HdmiOutput_GetStatus"),
    "graphics": ("NEXUS_Graphics2D_Open", "NEXUS_Surface_Create"),
    "decoders": ("NEXUS_AudioDecoder_Open", "NEXUS_VideoDecoder_Open"),
    "infrared": ("NEXUS_IrInput_Open", "NEXUS_IrInput_Read"),
    "transport": ("NEXUS_ParserBand_GetSettings", "NEXUS_PidChannel_Open",
                  "NEXUS_Recpump_Open"),
}


def exports(table):
    """Find externally visible, defined dynamic function symbols."""
    names = set()
    for line in table.splitlines():
        fields = line.split()
        if len(fields) < 8 or not fields[0].endswith(":"):
            continue
        _, _, _, symbol_type, binding, visibility, index, name = fields[:8]
        if (symbol_type in {"FUNC", "IFUNC"} and binding in {"GLOBAL", "WEAK"}
                and visibility in {"DEFAULT", "PROTECTED"} and index != "UND"):
            names.add(name.partition("@")[0])
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("libraries", nargs="+")
    args = parser.parse_args()
    results = {}
    for library in args.libraries:
        table = subprocess.run(
            ["readelf", "--wide", "--dyn-syms", "--", library],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout
        defined = exports(table)
        results[library] = {
            group: {name: name in defined for name in candidates}
            for group, candidates in GROUPS.items()
        }
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
