# Automated Palletizing Hub Process Spec

```yaml cad2sim:process
version: "1.0"
name: "Automated Palletizing Hub"
domain: "intralogistics"
material_hierarchy: ["pallet", "layer", "carton"]
strategy: "palletizing-priority"
stages:
  - {id: "asrs_supply", name: "AS/RS Supply", kind: "source", resource: "agv"}
  - {id: "depalletize", name: "Dual Depalletizers", kind: "depalletizer", station_group: "depalletizer"}
  - {id: "convey", name: "Dual Main Conveyors", kind: "conveyor"}
  - {id: "palletize", name: "7x Collaborative Palletizers", kind: "palletizer", station_group: "palletizer"}
  - {id: "asrs_finished", name: "AS/RS Finished Dock", kind: "sink", resource: "agv"}
flows:
  - {from: "asrs_supply", to: "depalletize", transport: "agv", unit: "pallet"}
  - {from: "depalletize", to: "convey", transport: "conveyor", unit: "carton"}
  - {from: "convey", to: "palletize", transport: "conveyor", unit: "carton"}
  - {from: "palletize", to: "asrs_finished", transport: "agv", unit: "pallet"}
```

```yaml cad2sim:params
version: "1.0"
seed: 20261207
shift_hours: 24
physical:
  conveyor_speed_mps: 4.0
  item_pitch_m: 0.4
  source_pallet_boxes: 106
  boxes_per_layer: 10
  finished_pallet_boxes: 60
equipment:
  depalletizer_bpm: 60
  depalletizer_pick_positions: 2
  palletizer_bpm: 12
  order_slots_per_palletizer: 2
  empty_pallet_swap_s: 10
agv:
  count: 6
  speed_mps: 1.2
  dock_seconds: 8.0
  enable_finished_pickup: true
  enable_prefetch: true
demand:
  total_boxes: 220000
  target_pick_boxes: 77000
assumptions:
  - {key: "conveyor_length_m", value: "from CAD", source: "cad", note: "Computed directly from DXF coordinates"}
  - {key: "conveyor_speed_mps", value: 4.0, source: "assumed", note: "Main line belt speed"}
  - {key: "item_pitch_m", value: 0.4, source: "assumed", note: "Center-to-center carton spacing"}
  - {key: "depalletizer_bpm", value: 60, source: "doc", note: "Dual-pick depalletizer spec"}
  - {key: "palletizer_bpm", value: 12, source: "measured", note: "50kg collaborative palletizer cycle"}
  - {key: "agv_speed_mps", value: 1.2, source: "assumed", note: "Latent AGV nominal travel speed"}
```
