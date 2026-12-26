# FreeCAD runs this when its window starts: the bridge through which an agent works in this FreeCAD (agent_bridge.py).
# To turn it off, remove this directory (or its link) from FreeCAD's Mod directory.
import agent_bridge

agent_bridge.start()
