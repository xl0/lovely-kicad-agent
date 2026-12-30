"""The sums of copper and current that need nothing but `math`: IPC-2152 by two fits, a via's barrel, short pulses. Sources and limits:
references/calc.md, references/power.md. mm, A, K, s."""
import math

RHO_20 = 1.72e-5      # ohm mm, annealed copper at 20 °C (IEC 60028)
ALPHA = 0.00393       # per K
MIL = 0.0254
MIL2 = MIL * MIL
LORENZ = 2.45e-8      # V²/K²
HEAT = 3.45e-3        # J/(mm³ K): 385 J/(kg K) x 8960 kg/m³


def area_2152(amps, dt):
    """mm² of copper: a fit to IPC-2152's universal chart (all copper weights, no plane, still air): the cautious one"""
    return (117.555 * dt ** -0.913 + 1.15) * amps ** (0.84 * dt ** -0.108 + 1.159) * MIL2


def amps_2152(area, dt):
    return (area / MIL2 / (117.555 * dt ** -0.913 + 1.15)) ** (1 / (0.84 * dt ** -0.108 + 1.159))


def width_brooks(amps, dt, cu):
    """mm: Brooks and Adam's fit to IPC-2152's own charts of outer tracks, dT = 215.3 I² W^-1.15 Th^-1 (mils)"""
    return (215.3 * amps ** 2 / dt / (cu / MIL)) ** (1 / 1.15) * MIL


def amps_brooks(width, dt, cu):
    return math.sqrt(dt * (width / MIL) ** 1.15 * (cu / MIL) / 215.3)


def barrel(drill, plating):
    """mm² of copper; drill: the finished hole, the plating round it"""
    return math.pi * (drill + plating) * plating


def own_heat(volts, t0=298.0):
    """K, at most, by which copper with this drop along it gets hotter than its ends, however shaped, if heat leaves only through
    the ends (Kohlrausch, with Wiedemann-Franz: Tm² - T0² = U² / 4L)"""
    return math.sqrt(t0 * t0 + volts * volts / (4 * LORENZ)) - t0


def pulse_heat(density, seconds):
    """K by which copper at 25 °C gets hotter if no heat leaves it (Onderdonk): A/mm², for so long"""
    x = ALPHA * RHO_20 * density * density * seconds / HEAT
    return math.inf if x > 50 else (1 / ALPHA + 5) * math.expm1(x)


def pulse_density(dt, seconds):
    """A/mm² that heat copper by dt in that time: pulse_heat the other way round"""
    return math.sqrt(HEAT / (ALPHA * RHO_20 * seconds) * math.log1p(dt / (1 / ALPHA + 5)))
