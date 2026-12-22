OLLAMA ?= ollama
OLLAMA_MODEL ?= qwen3.5:4b

.PHONY: demo rai-demo test deps-check model-pull ollama-check ros-build ros-shell ros-check ros-test ros-demo verify

demo:
	PYTHONPATH=src python3.12 -m embodied_agent "把桌上的红色积木放进盒子"

rai-demo:
	PYTHONPATH=src .venv/bin/python -m embodied_agent --planner rai "把桌上的红色积木放进盒子"

test:
	PYTHONPATH=src python3.12 -m unittest discover -s tests -v

deps-check:
	.venv/bin/python -c 'import importlib.metadata; print("lerobot=" + importlib.metadata.version("lerobot"))'
	.venv-rai/bin/python -c 'import importlib.metadata; print("rai-core=" + importlib.metadata.version("rai-core"))'

model-pull:
	$(OLLAMA) pull $(OLLAMA_MODEL)

ollama-check:
	curl -fsS http://127.0.0.1:11434/api/version
	$(OLLAMA) list | grep -F '$(OLLAMA_MODEL)'

ros-shell:
	docker run --rm -it \
		-v "$(CURDIR):/workspace/embodied-agent-dev" \
		embodied-agent-ros2 \
		bash -lc 'source /opt/ros/jazzy/setup.bash && source /workspace/ros2_ws/install/setup.bash && exec bash'

ros-build:
	docker build -t embodied-agent-ros2 -f docker/ros2.Dockerfile .

ros-check:
	docker run --rm \
		ghcr.io/ros-tooling/setup-ros-docker/setup-ros-docker-ubuntu-noble-ros-jazzy-ros-base:master \
		bash -lc 'source /opt/ros/jazzy/setup.bash && echo ROS_DISTRO=$$ROS_DISTRO && ros2 pkg list | grep -E "^(rclpy|ros2cli|std_msgs)$$"'

ros-test: ros-build
	docker run --rm embodied-agent-ros2 \
		bash -lc 'source /opt/ros/jazzy/setup.bash && cd /workspace/ros2_ws && colcon test --packages-select embodied_agent_ros --event-handlers console_direct+ && colcon test-result --verbose'

ros-demo: ros-build
	docker run --rm embodied-agent-ros2 \
		bash -lc 'source /opt/ros/jazzy/setup.bash && source /workspace/ros2_ws/install/setup.bash && ros2 run embodied_agent_ros loopback'

verify: test deps-check ros-check ros-test ros-demo

.PHONY: sim-ros sim-web
sim-ros: ros-build
	docker run --rm --name embodied-agent-sim -p 127.0.0.1:8766:8766 \
		embodied-agent-ros2 bash -lc 'source /opt/ros/jazzy/setup.bash && source /workspace/ros2_ws/install/setup.bash && ros2 run embodied_agent_ros simulation'

sim-web:
	PYTHONPATH=src .venv/bin/python -m embodied_agent.sim_app

.PHONY: sim-web-background
sim-web-background:
	.venv/bin/python scripts/start_sim_web.py

.PHONY: physics-build physics-ros physics-test
physics-build: ros-build
	docker build -t embodied-agent-physics -f docker/physics.Dockerfile .

physics-ros: physics-build
	docker run --rm --name embodied-agent-sim -p 127.0.0.1:8766:8766 embodied-agent-physics

physics-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -v

.PHONY: vision-test
vision-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -v

DATASET_ROOT ?= outputs/datasets/rgbd-demo
.PHONY: record-demo dataset-check dataset-test
record-demo:
	PYTHONPATH=src .venv/bin/python scripts/record_demonstrations.py --output "$(DATASET_ROOT)"

dataset-check:
	PYTHONPATH=src .venv/bin/python scripts/record_demonstrations.py --output "$(DATASET_ROOT)" --validate-only

dataset-test:
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache .venv/bin/python -m unittest discover -s tests/dataset -v

BC_DATASET ?= outputs/datasets/bc-positions-v1
BC_MODEL ?= outputs/models/context-bc-v1
BC_EVALUATION ?= outputs/evaluations/context-bc-v1
.PHONY: imitation-train imitation-evaluate
imitation-train:
	PYTHONPATH=src .venv/bin/python scripts/train_imitation.py train --dataset "$(BC_DATASET)" --output "$(BC_MODEL)"

imitation-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/train_imitation.py evaluate --dataset "$(BC_DATASET)" --model "$(BC_MODEL)" --output "$(BC_EVALUATION)"

FEEDBACK_OUTPUT ?= outputs/evaluations/feedback-test-v1
.PHONY: feedback-evaluate
feedback-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/evaluate_feedback.py --model "$(BC_MODEL)" --output "$(FEEDBACK_OUTPUT)"

.PHONY: physics-feedback
physics-feedback: physics-build
	test -f "$(BC_MODEL)/policy.npz" && test -f "$(BC_MODEL)/training.json"
	docker run --rm --name embodied-agent-sim -p 127.0.0.1:8766:8766 \
		-v "$(abspath $(BC_MODEL)):/models/context-bc:ro" -e SIM_POLICY_DIR=/models/context-bc \
		embodied-agent-physics

SLIP_OUTPUT ?= outputs/evaluations/slip-test-new
.PHONY: slip-evaluate
slip-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/evaluate_slip.py --model "$(BC_MODEL)" --output "$(SLIP_OUTPUT)"

RECOVERY_DATASET ?= outputs/datasets/recovery-new
.PHONY: recovery-record recovery-check recovery-data-test
recovery-record:
	PYTHONPATH=src .venv/bin/python scripts/record_recovery.py --model "$(BC_MODEL)" --output "$(RECOVERY_DATASET)"

recovery-check:
	PYTHONPATH=src .venv/bin/python scripts/record_recovery.py --output "$(RECOVERY_DATASET)" --validate-only

recovery-data-test:
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache RECOVERY_TEST_MODEL="$(BC_MODEL)" .venv/bin/python -m unittest discover -s tests/dataset -p test_recovery_data.py -v

TEMPORAL_DATASET ?= outputs/datasets/recovery-v2
TEMPORAL_INDEX ?= outputs/datasets/recovery-v2-temporal-v1.json
TEMPORAL_SPLIT ?= config/temporal-curation-split.json
.PHONY: temporal-prepare temporal-test
temporal-prepare:
	PYTHONPATH=src .venv/bin/python scripts/prepare_temporal.py --dataset "$(TEMPORAL_DATASET)" --output "$(TEMPORAL_INDEX)" --split "$(TEMPORAL_SPLIT)"

temporal-test:
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache .venv/bin/python -m unittest discover -s tests/dataset -p test_temporal_data.py -v

REACTIVE_DATASET ?= outputs/datasets/reactive-development-v2
REACTIVE_INDEX ?= outputs/datasets/reactive-development-v2-temporal.json
REACTIVE_MODEL ?= outputs/models/reactive-bc-v1
REACTIVE_EVALUATION ?= outputs/evaluations/reactive-bc-v1
REACTIVE_EXPERIMENT ?= config/reactive-experiment.json
.PHONY: reactive-record reactive-prepare reactive-train reactive-evaluate reactive-test
reactive-record:
	PYTHONPATH=src .venv/bin/python scripts/record_recovery.py --output "$(REACTIVE_DATASET)" --model "$(BC_MODEL)" --scenarios "$(REACTIVE_EXPERIMENT)" --group development

reactive-prepare:
	PYTHONPATH=src .venv/bin/python scripts/train_reactive.py prepare --dataset "$(REACTIVE_DATASET)" --experiment "$(REACTIVE_EXPERIMENT)" --output "$(REACTIVE_INDEX)"

reactive-train:
	PYTHONPATH=src .venv/bin/python scripts/train_reactive.py train --index "$(REACTIVE_INDEX)" --experiment "$(REACTIVE_EXPERIMENT)" --output "$(REACTIVE_MODEL)"

reactive-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/train_reactive.py evaluate --model "$(REACTIVE_MODEL)" --baseline "$(BC_MODEL)" --output "$(REACTIVE_EVALUATION)"

reactive-test:
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache .venv/bin/python -m unittest discover -s tests/dataset -p test_reactive.py -v

MEMORY_DATASET ?= outputs/datasets/reactive-development-v2
MEMORY_RUN ?= outputs/models/memory-bc-v2
MEMORY_EXPERIMENT ?= config/memory-extended-experiment.json
MEMORY_SELECTION ?= outputs/evaluations/memory-bc-v2-development
MEMORY_EVALUATION ?= outputs/evaluations/memory-bc-v2-test
.PHONY: memory-train memory-select memory-evaluate memory-test
memory-train:
	PYTHONPATH=src .venv/bin/python scripts/train_memory.py train --dataset "$(MEMORY_DATASET)" --experiment "$(MEMORY_EXPERIMENT)" --output "$(MEMORY_RUN)"

memory-select:
	PYTHONPATH=src .venv/bin/python scripts/train_memory.py select --run "$(MEMORY_RUN)" --output "$(MEMORY_SELECTION)"

memory-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/train_memory.py evaluate --run "$(MEMORY_RUN)" --selection "$(MEMORY_SELECTION)/selection.json" --baseline "$(BC_MODEL)" --output "$(MEMORY_EVALUATION)"

memory-test:
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache .venv/bin/python -m unittest discover -s tests/dataset -p test_memory_policy.py -v

CORRECTION_DATASET ?= outputs/datasets/corrections-v2
CORRECTION_MODEL ?= outputs/models/memory-bc-v2/epoch-2000
.PHONY: correction-record correction-check correction-test
correction-record:
	PYTHONPATH=src .venv/bin/python scripts/record_corrections.py --model "$(CORRECTION_MODEL)" --output "$(CORRECTION_DATASET)"

correction-check:
	PYTHONPATH=src .venv/bin/python scripts/record_corrections.py --output "$(CORRECTION_DATASET)" --validate-only

correction-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p test_grasp_quality.py -v
	PYTHONPATH=src HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache CORRECTION_TEST_DATASET="$(CORRECTION_DATASET)" .venv/bin/python -m unittest discover -s tests/dataset -p test_correction_data.py -v

.PHONY: correction-expand correction-finetune correction-select correction-finetune-test
correction-expand:
	PYTHONPATH=src .venv/bin/python scripts/record_corrections.py --output outputs/datasets/corrections-expanded-v1 --scenarios config/correction-expanded-scenarios.json

correction-finetune:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py

correction-select:
	PYTHONPATH=src .venv/bin/python scripts/train_memory.py select --run outputs/models/memory-correction-v1 --output outputs/evaluations/memory-correction-v1-development

correction-finetune-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/dataset -p test_correction_finetune.py -v

.PHONY: correction-diagnose correction-early-record correction-early-train correction-early-select diagnostics-test
correction-diagnose:
	PYTHONPATH=src .venv/bin/python scripts/diagnose_correction_policy.py

correction-early-record:
	PYTHONPATH=src .venv/bin/python scripts/record_corrections.py --model outputs/models/memory-correction-v1/epoch-600 --scenarios config/correction-early-scenarios.json --output outputs/datasets/corrections-early-v1

correction-early-train:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/memory-correction-v1/epoch-600 --corrections outputs/datasets/corrections-early-v1 --experiment config/correction-early-experiment.json --output outputs/models/memory-correction-v2

correction-early-select:
	PYTHONPATH=src .venv/bin/python scripts/train_memory.py select --run outputs/models/memory-correction-v2 --output outputs/evaluations/memory-correction-v2-development

diagnostics-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_policy_diagnostics.py -v

.PHONY: action-chain-audit action-chain-test
action-chain-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_action_chain.py

action-chain-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_action_chain.py -v

.PHONY: input-feedback-audit input-feedback-test
input-feedback-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_input_feedback.py

input-feedback-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_input_feedback.py -v

.PHONY: joint-sensitivity-audit joint-sensitivity-test
joint-sensitivity-audit:
	PYTHONPATH=src:. HF_HUB_OFFLINE=1 HF_DATASETS_OFFLINE=1 HF_HOME=outputs/hf-cache .venv/bin/python scripts/audit_joint_sensitivity.py

joint-sensitivity-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_joint_sensitivity.py -v

.PHONY: joint-training-control joint-training-augmented joint-training-evaluate joint-augmentation-test
joint-training-control:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/memory-correction-v1/epoch-600 --corrections outputs/datasets/corrections-early-v1 --experiment config/joint-training-control.json --output outputs/models/joint-training-control

joint-training-augmented:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/memory-correction-v1/epoch-600 --corrections outputs/datasets/corrections-early-v1 --experiment config/joint-training-augmented.json --output outputs/models/joint-training-augmented

joint-training-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_joint_training.py

joint-augmentation-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/dataset -p test_joint_augmentation.py -v

.PHONY: joint-seeds-train joint-seeds-evaluate joint-replication-test
joint-seeds-train:
	PYTHONPATH=src:. .venv/bin/python scripts/replicate_joint_training.py train

joint-seeds-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/replicate_joint_training.py evaluate

joint-replication-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/dataset -p test_joint_replication.py -v

.PHONY: state-targets-audit state-targets-test
state-targets-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_state_targets.py

state-targets-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_state_targets.py -v

.PHONY: state-distill-targets state-distill-control state-distill-train state-distill-evaluate local-targets-test
state-distill-targets:
	PYTHONPATH=src:. .venv/bin/python -c 'from scripts.audit_state_targets import audit; audit("outputs/datasets/state-distill-targets-v1", ("train",))'

state-distill-control:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/joint-training-control/epoch-300 --corrections outputs/datasets/corrections-early-v1 --experiment config/state-distill-control.json --output outputs/models/state-distill-control

state-distill-train:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/joint-training-control/epoch-300 --corrections outputs/datasets/corrections-early-v1 --experiment config/state-distill-distilled.json --output outputs/models/state-distill-distilled

state-distill-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_state_distillation.py

local-targets-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/dataset -p test_local_targets.py -v

.PHONY: correction-onpolicy-record multistep-targets-audit multistep-targets-test
correction-onpolicy-record:
	PYTHONPATH=src .venv/bin/python scripts/record_corrections.py --model outputs/models/state-distill-distilled/epoch-300 --scenarios config/correction-onpolicy-scenarios.json --output outputs/datasets/corrections-onpolicy-v1

multistep-targets-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_multistep_targets.py

multistep-targets-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_multistep_targets.py -v

.PHONY: completion-targets completion-train completion-evaluate future-targets-test
completion-targets:
	PYTHONPATH=src .venv/bin/python scripts/prepare_completion_targets.py

completion-train:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/state-distill-distilled/epoch-300 --corrections outputs/datasets/corrections-onpolicy-v1 --experiment config/completion-bc.json --output outputs/models/completion-bc
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/state-distill-distilled/epoch-300 --corrections outputs/datasets/corrections-onpolicy-v1 --experiment config/completion-unmasked.json --output outputs/models/completion-unmasked
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/state-distill-distilled/epoch-300 --corrections outputs/datasets/corrections-onpolicy-v1 --experiment config/completion-masked.json --output outputs/models/completion-masked

completion-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_completion_mask.py

future-targets-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/dataset -p test_future_targets.py -v

.PHONY: success-replay-prepare success-replay-train success-replay-evaluate success-replay-test
success-replay-prepare:
	PYTHONPATH=src .venv/bin/python scripts/prepare_success_replay.py

success-replay-train:
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/state-distill-distilled/epoch-300 --corrections outputs/datasets/corrections-onpolicy-v1 --experiment config/success-replay-control.json --output outputs/models/success-replay-control
	PYTHONPATH=src .venv/bin/python scripts/finetune_corrections.py --pretrained outputs/models/state-distill-distilled/epoch-300 --corrections outputs/datasets/corrections-onpolicy-v1 --experiment config/success-replay-replay.json --output outputs/models/success-replay-replay

success-replay-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/evaluate_success_replay.py

success-replay-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/dataset -p test_success_replay.py -v

.PHONY: replay-divergence-audit trajectory-divergence-test
replay-divergence-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_replay_divergence.py
	PYTHONPATH=src .venv/bin/python scripts/summarize_replay_divergence.py

trajectory-divergence-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p test_trajectory_divergence.py -v

.PHONY: contact-recovery-record contact-recovery-test
contact-recovery-record:
	PYTHONPATH=src .venv/bin/python scripts/collect_contact_recovery.py

contact-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_contact_recovery.py -v

.PHONY: contact-stable-record contact-stable-test
contact-stable-record:
	PYTHONPATH=src:. .venv/bin/python -c 'from scripts.collect_contact_recovery import main; main("config/correction-contact-stable-scenarios.json", "outputs/datasets/corrections-contact-stable-v1", "docs/evaluations/contact-stable-v1.json")'

contact-stable-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p test_stable_contact_expert.py -v

.PHONY: contact-stable-compare
contact-stable-compare:
	PYTHONPATH=src .venv/bin/python scripts/compare_contact_experts.py

.PHONY: contact-vision-audit contact-vision-summary perception-diagnostics-test
contact-vision-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_contact_vision.py
	PYTHONPATH=src .venv/bin/python scripts/summarize_contact_vision.py

contact-vision-summary:
	PYTHONPATH=src .venv/bin/python scripts/summarize_contact_vision.py

perception-diagnostics-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_perception_diagnostics.py -v

.PHONY: contact-oriented-record contact-oriented-compare
contact-oriented-record:
	PYTHONPATH=src:. .venv/bin/python -c 'from scripts.collect_contact_recovery import main; main("config/correction-contact-oriented-scenarios.json", "outputs/datasets/corrections-contact-oriented-v1", "docs/evaluations/contact-oriented-v1.json")'

contact-oriented-compare:
	PYTHONPATH=src .venv/bin/python scripts/compare_oriented_recovery.py

.PHONY: bounded-wait-audit
bounded-wait-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_bounded_wait.py

.PHONY: support-reach-audit support-reach-test
support-reach-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_support_reach.py

support-reach-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p test_support_reach.py -v

.PHONY: visible-geometry-audit visible-geometry-test
visible-geometry-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_visible_geometry.py

visible-geometry-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_visible_geometry.py -v

.PHONY: conservative-geometry-audit conservative-geometry-test
conservative-geometry-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_conservative_geometry.py

conservative-geometry-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_conservative_geometry.py -v

.PHONY: geometry-error-audit geometry-error-test
geometry-error-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_geometry_error.py

geometry-error-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_geometry_error.py -v

.PHONY: rgbd-filter-audit rgbd-filter-test
rgbd-filter-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_rgbd_filter.py

rgbd-filter-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_rgbd_filter.py -v

.PHONY: envelope-stress-audit filtered-envelope-test
envelope-stress-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_envelope_stress.py

filtered-envelope-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_filtered_envelope.py -v

.PHONY: gripper-sweep-audit gripper-sweep-test
gripper-sweep-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_gripper_sweep.py

gripper-sweep-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p test_gripper_sweep.py -v

.PHONY: gripper-sweep-refined-audit
gripper-sweep-refined-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_gripper_sweep.py --refine

.PHONY: overlap-attribution-audit box-overlap-test
overlap-attribution-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_overlap_attribution.py

box-overlap-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p test_box_overlap.py -v

.PHONY: directional-envelope-audit directional-envelope-test
directional-envelope-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_directional_envelope.py

directional-envelope-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_directional_envelope.py -v

.PHONY: plane-groups-audit plane-groups-test
plane-groups-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_plane_groups.py

plane-groups-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_plane_groups.py -v

.PHONY: plane-stability-audit plane-stability-test
plane-stability-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_plane_stability.py

plane-stability-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_plane_stability.py -v

.PHONY: plane-holdout-audit plane-holdout-test
plane-holdout-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_plane_holdout.py

plane-holdout-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_plane_holdout.py -v

.PHONY: depth-ramp-audit depth-ramp-test
depth-ramp-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_depth_ramp.py

depth-ramp-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_depth_ramp.py -v

.PHONY: cube-consistency-audit cube-consistency-test
cube-consistency-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_cube_consistency.py

cube-consistency-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_cube_consistency.py -v

.PHONY: reference-plane-audit reference-plane-test
reference-plane-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_reference_plane.py

reference-plane-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_reference_plane.py -v

.PHONY: reference-mismatch-audit reference-mismatch-test
reference-mismatch-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_reference_mismatch.py

reference-mismatch-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_reference_mismatch.py -v

.PHONY: multiplane-reference-audit multiplane-reference-test
multiplane-reference-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_multiplane_reference.py

multiplane-reference-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_multiplane_reference.py -v

.PHONY: reference-fit-audit reference-fit-test
reference-fit-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_reference_fit.py

reference-fit-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_reference_fit.py -v

.PHONY: redundant-reference-audit redundant-reference-test
redundant-reference-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_redundant_reference.py

redundant-reference-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_redundant_reference.py -v

.PHONY: reference-uncertainty-audit reference-uncertainty-test
reference-uncertainty-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_reference_uncertainty.py

reference-uncertainty-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_reference_uncertainty.py -v

.PHONY: reference-statistics-audit reference-statistics-test
reference-statistics-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_reference_statistics.py

reference-statistics-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_reference_statistics.py -v

.PHONY: repeated-exposure-audit repeated-exposure-test
repeated-exposure-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_repeated_exposure.py

repeated-exposure-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/vision -p test_repeated_exposure.py -v

.PHONY: exposure-batches-audit exposure-batches-test
exposure-batches-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_exposure_batches.py

exposure-batches-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_exposure_batches.py -v

.PHONY: exposure-uncertainty-audit exposure-uncertainty-test
exposure-uncertainty-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_exposure_uncertainty.py

exposure-uncertainty-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_exposure_uncertainty.py -v

.PHONY: exposure-ablation-audit exposure-ablation-test
exposure-ablation-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_exposure_ablation.py

exposure-ablation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_exposure_ablation.py -v

.PHONY: fit-stalls-audit fit-stalls-test
fit-stalls-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_fit_stalls.py

fit-stalls-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_fit_diagnostics.py -v

.PHONY: fit-stop-audit fit-stop-test
fit-stop-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_fit_stop.py

fit-stop-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_fit_candidate.py -v

.PHONY: fit-stress-audit fit-stress-test
fit-stress-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_fit_stress.py

fit-stress-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_fit_stress.py -v

.PHONY: fit-reliability-audit fit-reliability-test
fit-reliability-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_fit_reliability.py

fit-reliability-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_fit_reliability.py -v

.PHONY: external-reference-audit external-reference-test
external-reference-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_external_reference.py

external-reference-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_external_reference.py -v

.PHONY: external-reference-stress-audit external-reference-stress-test
external-reference-stress-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_external_reference_stress.py

external-reference-stress-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_external_reference_stress.py -v

.PHONY: external-observation-contract-test external-observation-contract-demo
external-observation-contract-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_external_observation_contract.py -v

external-observation-contract-demo:
	PYTHONPATH=src:. .venv/bin/python scripts/import_external_observations.py --input examples/external-observations/observations.json --policy examples/external-observations/policy.json --evidence-root examples/external-observations/evidence --as-of 2026-10-14T10:00:01+08:00 --report outputs/external-observation-import.json

.PHONY: external-joint-test external-joint-demo
external-joint-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/vision -p test_external_joint.py -v

external-joint-demo:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_external_joint.py --observations examples/external-joint/observations.json --policy examples/external-observations/policy.json --evidence-root examples/external-observations/evidence --visual examples/external-joint/visual.json --as-of 2026-10-14T10:00:01+08:00 --report outputs/external-joint-report.json

CONTACT_WATCHDOG_OUTPUT ?= outputs/evaluations/contact-watchdog-v1

.PHONY: contact-watchdog-audit contact-watchdog-test
contact-watchdog-audit:
	PYTHONPATH=src .venv/bin/python scripts/audit_contact_watchdog.py --output "$(CONTACT_WATCHDOG_OUTPUT)"

contact-watchdog-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests/physics -p 'test_contact_watchdog.py' -v

POLICY_GENERALIZATION_OUTPUT ?= outputs/evaluations/policy-generalization-v1
.PHONY: policy-generalization-evaluate policy-generalization-test
policy-generalization-evaluate:
	PYTHONPATH=src .venv/bin/python scripts/evaluate_policy_generalization.py --output "$(POLICY_GENERALIZATION_OUTPUT)"

policy-generalization-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_policy_generalization.py' -v

.PHONY: console-interaction-check
console-interaction-check:
	.venv/bin/python scripts/check_console_interactions.py

.PHONY: learned-interaction-check
learned-interaction-check:
	.venv/bin/python scripts/check_learned_interactions.py

.PHONY: planning-cancellation-check
planning-cancellation-check:
	.venv/bin/python -u scripts/check_planning_cancellation.py

.PHONY: stop-disconnect-check
stop-disconnect-check:
	.venv/bin/python -u scripts/check_stop_disconnect.py

.PHONY: stop-timeout-check
stop-timeout-check:
	.venv/bin/python -u scripts/check_stop_disconnect.py --fault timeout --report outputs/stop-timeout-v1.json

.PHONY: history-web-test
history-web-test:
	node --test tests/web/history.test.cjs

ACQUISITION_RECOVERY_OUTPUT ?= outputs/evaluations/acquisition-recovery-v1
.PHONY: acquisition-recovery-test acquisition-recovery-evaluate
acquisition-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_acquisition*.py' -v

acquisition-recovery-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_acquisition_recovery.py --output "$(ACQUISITION_RECOVERY_OUTPUT)"

RECOVERY_POSITIVES_OUTPUT ?= outputs/evaluations/recovery-positives-v2
DESCENT_RECOVERY_OUTPUT ?= outputs/evaluations/descent-recovery-v2
.PHONY: descent-recovery-test recovery-positives-evaluate descent-recovery-evaluate
descent-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_descent_watchdog.py' -v

recovery-positives-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_recovery_positives.py --output "$(RECOVERY_POSITIVES_OUTPUT)"

descent-recovery-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_descent_recovery.py --output "$(DESCENT_RECOVERY_OUTPUT)"

RECOVERY_VALIDATION_OUTPUT ?= outputs/evaluations/recovery-validation-v1
.PHONY: recovery-validation-test recovery-validation-evaluate
recovery-validation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recovery_validation.py' -v

recovery-validation-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_recovery_validation.py --output "$(RECOVERY_VALIDATION_OUTPUT)"

CONTACT_FAULTS_OUTPUT ?= outputs/evaluations/contact-faults-v2
.PHONY: contact-faults-test contact-faults-evaluate
contact-faults-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_contact_faults.py' -v

contact-faults-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --output "$(CONTACT_FAULTS_OUTPUT)"

CONTACT_CONSISTENCY_OUTPUT ?= outputs/evaluations/contact-consistency-v1
.PHONY: contact-consistency-test contact-consistency-evaluate
contact-consistency-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_contact_consistency.py' -v

contact-consistency-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --contact-consistency --output "$(CONTACT_CONSISTENCY_OUTPUT)"

CONTACT_BOUNDARIES_OFF_OUTPUT ?= outputs/evaluations/contact-boundaries-off-v1
CONTACT_BOUNDARIES_ON_OUTPUT ?= outputs/evaluations/contact-boundaries-on-v1
.PHONY: contact-boundaries-test contact-boundaries-evaluate
contact-boundaries-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_contact_boundaries.py' -v

contact-boundaries-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --config config/contact-consistency-boundaries.json --output "$(CONTACT_BOUNDARIES_OFF_OUTPUT)"
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --config config/contact-consistency-boundaries.json --contact-consistency --output "$(CONTACT_BOUNDARIES_ON_OUTPUT)"

CONTACT_RELEASE_LIMIT_OUTPUT ?= outputs/evaluations/contact-release-limit-v2
.PHONY: contact-release-limit-test contact-release-limit-evaluate
contact-release-limit-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_limit.py' -v

contact-release-limit-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --config config/contact-release-limit.json --contact-consistency --output "$(CONTACT_RELEASE_LIMIT_OUTPUT)"
	PYTHONPATH=src:. .venv/bin/python scripts/check_release_limit.py --report "$(CONTACT_RELEASE_LIMIT_OUTPUT)/report.json" --output "$(CONTACT_RELEASE_LIMIT_OUTPUT)/limit-check.json"

CONTACT_DELAYED_RELEASE_OUTPUT ?= outputs/evaluations/contact-delayed-release-v2
.PHONY: contact-delayed-release-evaluate
contact-delayed-release-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_contact_faults.py --config config/contact-delayed-release.json --contact-consistency --output "$(CONTACT_DELAYED_RELEASE_OUTPUT)"

RELEASE_CONFIRMATION_OUTPUT ?= outputs/evaluations/release-confirmation-v3
.PHONY: release-confirmation-test release-confirmation-evaluate
release-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_confirmation.py' -v

release-confirmation-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --output "$(RELEASE_CONFIRMATION_OUTPUT)"

RELEASE_OBSERVER_OUTPUT ?= outputs/evaluations/release-observer-v2
.PHONY: release-observer-test release-observer-evaluate
release-observer-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_observer.py' -v

release-observer-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_observer.py --output "$(RELEASE_OBSERVER_OUTPUT)"

RELEASE_OFFSET_OUTPUT ?= outputs/evaluations/release-offset-v2
.PHONY: release-offset-view-evaluate
release-offset-view-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_observer.py --view offset --output "$(RELEASE_OFFSET_OUTPUT)-playback"
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --view offset --output "$(RELEASE_OFFSET_OUTPUT)-landings"

RELEASE_EXPANDED_OUTPUT ?= outputs/evaluations/release-offset-expanded-v2
.PHONY: release-offset-expanded-evaluate
release-offset-expanded-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --view offset --suite expanded --output "$(RELEASE_EXPANDED_OUTPUT)"

RELEASE_SEMANTICS_OUTPUT ?= outputs/evaluations/release-semantics-v3
.PHONY: release-semantics-evaluate
release-semantics-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --view offset --suite expanded --output "$(RELEASE_SEMANTICS_OUTPUT)"

RELEASE_LATE_WINDOW_OUTPUT ?= outputs/evaluations/release-late-window-v2
.PHONY: release-late-window-evaluate
release-late-window-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --view offset --suite expanded --observe-seconds 6 --output "$(RELEASE_LATE_WINDOW_OUTPUT)"

RELEASE_WINDOW_VALIDATION_OUTPUT ?= outputs/evaluations/release-window-validation-v2
.PHONY: release-window-validation-evaluate
release-window-validation-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_confirmation.py --view offset --suite validation --observe-seconds 6 --output "$(RELEASE_WINDOW_VALIDATION_OUTPUT)"

RELEASE_REVIEW_OUTPUT ?= outputs/evaluations/release-review-v3
.PHONY: release-review-test release-review-evaluate
release-review-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_review.py' -v

release-review-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_review.py --output "$(RELEASE_REVIEW_OUTPUT)"

RELEASE_REVIEW_LIVE_OUTPUT ?= outputs/evaluations/release-review-live-v2
.PHONY: release-review-live-evaluate
release-review-live-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_release_observer.py --view offset --review --output "$(RELEASE_REVIEW_LIVE_OUTPUT)"

.PHONY: observation-capture-test
observation-capture-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_observation_capture.py' -v

EXPOSURE_TIMING_OUTPUT ?= outputs/exposure-timing-v2.json
.PHONY: exposure-confirmation-test exposure-timing-check
exposure-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_exposure_confirmation.py' -v

exposure-timing-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_exposure_timing.py --output "$(EXPOSURE_TIMING_OUTPUT)"

EXPOSURE_PIPELINE_OUTPUT ?= outputs/exposure-pipeline-v2.json
.PHONY: exposure-pipeline-test exposure-pipeline-check
exposure-pipeline-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_exposure_observer.py' -v

exposure-pipeline-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_exposure_pipeline.py --output "$(EXPOSURE_PIPELINE_OUTPUT)"

EXPOSURE_STRESS_OUTPUT ?= outputs/exposure-stress-v3.json
.PHONY: exposure-stress-test exposure-stress-check
exposure-stress-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_exposure_stress.py' -v

exposure-stress-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_exposure_pipeline.py --suite stress --output "$(EXPOSURE_STRESS_OUTPUT)"

.PHONY: camera-process-test
camera-process-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_camera_process.py' -v

.PHONY: process-exposure-test
process-exposure-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_process_exposure_observer.py' -v

.PHONY: camera-recovery-test
camera-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recovery_exposure_observer.py' -v

RECOVERY_REPORT_OUTPUT ?= outputs/recovery-report-v2.json
.PHONY: recovery-report-test recovery-report-check
recovery-report-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recovery_report.py' -v

recovery-report-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_recovery_reports.py --output "$(RECOVERY_REPORT_OUTPUT)"

RECOVERY_AUDIT_INPUT ?= docs/evaluations/recovery-report-v1.json
RECOVERY_AUDIT_OUTPUT ?= outputs/recovery-audit-v2.json
.PHONY: recovery-audit-test recovery-audit-check
recovery-audit-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recovery_audit.py' -v

recovery-audit-check:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_recovery_reports.py "$(RECOVERY_AUDIT_INPUT)" --output "$(RECOVERY_AUDIT_OUTPUT)"

RECOVERY_REPLAY_OUTPUT ?= outputs/recovery-replay-v3.json
.PHONY: recovery-replay-test recovery-replay-check
recovery-replay-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recovery_replay.py' -v

recovery-replay-check:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_recovery_reports.py docs/evaluations/recovery-evidence-v2.json docs/evaluations/recovery-evidence-v1.json --output "$(RECOVERY_REPLAY_OUTPUT)"

RELEASE_STABILITY_OUTPUT ?= outputs/release-stability-v3.json
.PHONY: release-stability-test release-stability-audit
release-stability-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_stability_oracle.py' -v

release-stability-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_release_stability.py --output "$(RELEASE_STABILITY_OUTPUT)"

STABILITY_INTERRUPTION_OUTPUT ?= outputs/stability-interruptions-v2.json
.PHONY: stability-interruption-test stability-interruption-audit
stability-interruption-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_release_interruptions.py' -v

stability-interruption-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_stability_interruptions.py --output "$(STABILITY_INTERRUPTION_OUTPUT)"

POST_CONFIRMATION_OUTPUT ?= outputs/post-confirmation-watch-v2.json
.PHONY: post-confirmation-test post-confirmation-check
post-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_post_confirmation_watch.py' -v

post-confirmation-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_post_confirmation_watch.py --output "$(POST_CONFIRMATION_OUTPUT)"

.PHONY: process-post-confirmation-test
process-post-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_process_post_confirmation.py' -v

.PHONY: followup-ownership-test
followup-ownership-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_followup_ownership.py' -v

.PHONY: followup-clock-test
followup-clock-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_followup_clocks.py' -v

FOLLOWUP_STRESS_OUTPUT ?= outputs/followup-stress-v2.json
.PHONY: followup-stress-test followup-stress-audit
followup-stress-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_followup_stress.py' -v

followup-stress-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_followup_stress.py --output "$(FOLLOWUP_STRESS_OUTPUT)"

.PHONY: followup-coverage-test
followup-coverage-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_followup_coverage.py' -v

FOLLOWUP_COVERAGE_INPUT ?= docs/evaluations/followup-coverage-evidence-v1.json
FOLLOWUP_COVERAGE_AUDIT_OUTPUT ?= outputs/followup-coverage-audit-v2.json
.PHONY: followup-coverage-audit-test followup-coverage-audit
followup-coverage-audit-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_followup_coverage_audit.py' -v

followup-coverage-audit:
	PYTHONPATH=src:. .venv/bin/python scripts/audit_followup_coverage.py "$(FOLLOWUP_COVERAGE_INPUT)" --output "$(FOLLOWUP_COVERAGE_AUDIT_OUTPUT)"

POST_ALERT_OUTPUT ?= outputs/post-alert-verification-v2.json
.PHONY: post-alert-test post-alert-evaluate
post-alert-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_post_alert*.py' -v

post-alert-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_post_alert_verification.py --output "$(POST_ALERT_OUTPUT)"

PROCESS_POST_ALERT_OUTPUT ?= outputs/process-post-alert-v2.json
.PHONY: process-post-alert-test process-post-alert-check
process-post-alert-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_process_post_alert*.py' -v

process-post-alert-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_process_post_alert.py --output "$(PROCESS_POST_ALERT_OUTPUT)"

ACTIVE_VIEW_OUTPUT ?= outputs/evaluations/active-view-new
.PHONY: active-view-test active-view-evaluate
active-view-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_active_view.py' -v

active-view-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_active_view.py --output "$(ACTIVE_VIEW_OUTPUT)"

CROSS_VIEW_OUTPUT ?= outputs/evaluations/cross-view-new
.PHONY: cross-view-test cross-view-evaluate
cross-view-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_cross_view.py' -v

cross-view-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_cross_view.py --output "$(CROSS_VIEW_OUTPUT)"

REFERENCE_CONFIRMATION_OUTPUT ?= outputs/evaluations/reference-confirmation-new
.PHONY: reference-confirmation-test reference-confirmation-evaluate
reference-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_reference*.py' -v

reference-confirmation-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_reference_confirmation.py --output "$(REFERENCE_CONFIRMATION_OUTPUT)"

RIGID_REFERENCE_OUTPUT ?= outputs/evaluations/rigid-reference-new
.PHONY: rigid-reference-test rigid-reference-evaluate
rigid-reference-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_rigid_reference.py' -v

rigid-reference-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_rigid_reference.py --output "$(RIGID_REFERENCE_OUTPUT)"

UNCERTAINTY_CONFIRMATION_OUTPUT ?= outputs/uncertainty-confirmation-new.json
.PHONY: uncertainty-confirmation-test uncertainty-confirmation-evaluate
uncertainty-confirmation-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_uncertainty_confirmation.py' -v

uncertainty-confirmation-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_uncertainty_confirmation.py --output "$(UNCERTAINTY_CONFIRMATION_OUTPUT)"

UNCERTAINTY_VIEW_OUTPUT ?= outputs/uncertainty-view-new.json
.PHONY: uncertainty-view-test uncertainty-view-evaluate
uncertainty-view-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_uncertainty_view.py' -v

uncertainty-view-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_uncertainty_view.py --output "$(UNCERTAINTY_VIEW_OUTPUT)"

RENDERED_PRECISION_OUTPUT ?= outputs/evaluations/rendered-precision-new
.PHONY: rendered-precision-test rendered-precision-evaluate
rendered-precision-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_empirical_bounds.py' -v
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_uncertainty*.py' -v

rendered-precision-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_rendered_precision.py --output "$(RENDERED_PRECISION_OUTPUT)"

PROFILE_ADMISSION_OUTPUT ?= outputs/evaluations/profile-admission-new
.PHONY: profile-admission-test profile-admission-evaluate
profile-admission-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_profile_admission.py' -v

profile-admission-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_profile_admission.py --output "$(PROFILE_ADMISSION_OUTPUT)"

REFERENCE_COMPONENTS_OUTPUT ?= outputs/evaluations/reference-components-new
.PHONY: reference-components-test reference-components-evaluate
reference-components-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_reference*.py' -v

reference-components-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_reference_components.py --output "$(REFERENCE_COMPONENTS_OUTPUT)"

REFERENCE_DEPTH_COVERAGE_OUTPUT ?= outputs/evaluations/reference-depth-coverage-new
.PHONY: reference-depth-coverage-test reference-depth-coverage-evaluate
reference-depth-coverage-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_reference*.py' -v

reference-depth-coverage-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_reference_depth_coverage.py --output "$(REFERENCE_DEPTH_COVERAGE_OUTPUT)"

TEMPORAL_REFERENCE_OUTPUT ?= outputs/evaluations/temporal-reference-new
.PHONY: temporal-reference-test temporal-reference-evaluate
temporal-reference-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_temporal_reference.py' -v

temporal-reference-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_temporal_reference.py --output "$(TEMPORAL_REFERENCE_OUTPUT)"

SETTLED_REFERENCE_OUTPUT ?= outputs/evaluations/settled-reference-new
.PHONY: settled-reference-test settled-reference-evaluate
settled-reference-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_settled_reference.py' -v

settled-reference-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_settled_reference.py --output "$(SETTLED_REFERENCE_OUTPUT)"

FORCE_DISTURBANCE_OUTPUT ?= outputs/evaluations/force-disturbance-new
FORCE_DISTURBANCE_INTERVAL ?= 0.2
.PHONY: force-disturbance-test force-disturbance-evaluate
force-disturbance-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_force_disturbance.py' -v

force-disturbance-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_force_disturbance.py --frame-interval "$(FORCE_DISTURBANCE_INTERVAL)" --output "$(FORCE_DISTURBANCE_OUTPUT)"

SAMPLING_PHASE_OUTPUT ?= outputs/evaluations/sampling-phase-new
.PHONY: sampling-phase-test sampling-phase-evaluate
sampling-phase-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_observation_schedule.py' -v

sampling-phase-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_sampling_phase.py --output "$(SAMPLING_PHASE_OUTPUT)"

RANDOM_SAMPLING_OUTPUT ?= outputs/evaluations/random-sampling-new
.PHONY: random-sampling-test random-sampling-evaluate
random-sampling-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_random_observation_schedule.py' -v

random-sampling-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_random_sampling.py --output "$(RANDOM_SAMPLING_OUTPUT)"

CONFIRMATION_CHALLENGE_OUTPUT ?= outputs/evaluations/confirmation-challenge-new
.PHONY: confirmation-challenge-test confirmation-challenge-evaluate
confirmation-challenge-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_confirmation_challenge.py' -v

confirmation-challenge-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_confirmation_challenge.py --output "$(CONFIRMATION_CHALLENGE_OUTPUT)"

DELIVERED_CHALLENGE_OUTPUT ?= outputs/evaluations/delivered-challenge-new
.PHONY: delivered-challenge-test delivered-challenge-evaluate
delivered-challenge-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_delivered_challenge.py' -v

delivered-challenge-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_delivered_challenge.py --output "$(DELIVERED_CHALLENGE_OUTPUT)"

DELIVERY_BUDGET_OUTPUT ?= outputs/evaluations/delivery-budget-new
.PHONY: delivery-budget-evaluate
delivery-budget-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_delivery_budget.py --output "$(DELIVERY_BUDGET_OUTPUT)"

SERIAL_CHALLENGE_OUTPUT ?= outputs/evaluations/serial-challenge-new
.PHONY: serial-challenge-test serial-challenge-evaluate
serial-challenge-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_serial_challenge.py' -v

serial-challenge-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_serial_challenge.py --output "$(SERIAL_CHALLENGE_OUTPUT)"

PIPELINED_CHALLENGE_OUTPUT ?= outputs/evaluations/pipelined-challenge-new
.PHONY: pipelined-challenge-test pipelined-challenge-evaluate
pipelined-challenge-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_pipelined_challenge.py' -v

pipelined-challenge-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_pipelined_challenge.py --output "$(PIPELINED_CHALLENGE_OUTPUT)"

PIPELINE_JITTER_OUTPUT ?= outputs/evaluations/pipeline-jitter-new
.PHONY: pipeline-jitter-test pipeline-jitter-evaluate
pipeline-jitter-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_pipeline_jitter.py' -v

pipeline-jitter-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_pipeline_jitter.py --output "$(PIPELINE_JITTER_OUTPUT)"

SPACED_CHALLENGE_OUTPUT ?= outputs/evaluations/spaced-challenge-new
.PHONY: spaced-challenge-test spaced-challenge-evaluate
spaced-challenge-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_spaced_challenge.py' -v

spaced-challenge-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_spaced_challenge.py --output "$(SPACED_CHALLENGE_OUTPUT)"

SAMPLING_ALIASES_OUTPUT ?= outputs/evaluations/sampling-aliases-new
.PHONY: sampling-aliases-test sampling-aliases-evaluate
sampling-aliases-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_sampling_aliases.py' -v

sampling-aliases-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_sampling_aliases.py --output "$(SAMPLING_ALIASES_OUTPUT)"

UNEQUAL_SAMPLING_OUTPUT ?= outputs/evaluations/unequal-sampling-new
.PHONY: unequal-sampling-test unequal-sampling-evaluate
unequal-sampling-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_aperiodic_challenge.py' -v

unequal-sampling-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_unequal_sampling.py --output "$(UNEQUAL_SAMPLING_OUTPUT)"

PHASE_SWEEP_OUTPUT ?= outputs/evaluations/phase-sweep-new
.PHONY: phase-sweep-test phase-sweep-evaluate
phase-sweep-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_phase_sweep_challenge.py' -v

phase-sweep-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_phase_sweep.py --output "$(PHASE_SWEEP_OUTPUT)"

MOTION_SHAPES_OUTPUT ?= outputs/evaluations/motion-shapes-new
.PHONY: motion-shapes-test motion-shapes-evaluate
motion-shapes-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_motion_shapes.py' -v

motion-shapes-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_motion_shapes.py --output "$(MOTION_SHAPES_OUTPUT)"

FRESH_WITNESS_OUTPUT ?= outputs/evaluations/fresh-witness-new
.PHONY: fresh-witness-test fresh-witness-evaluate
fresh-witness-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_fresh_witness.py' -v

fresh-witness-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_fresh_witness.py --output "$(FRESH_WITNESS_OUTPUT)"

TWO_STAGE_CAPTURE_OUTPUT ?= outputs/evaluations/two-stage-capture-new
.PHONY: two-stage-capture-test two-stage-capture-evaluate
two-stage-capture-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_two_stage_capture.py' -v

two-stage-capture-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_two_stage_capture.py --output "$(TWO_STAGE_CAPTURE_OUTPUT)"

TWO_STAGE_RUNTIME_OUTPUT ?= outputs/evaluations/two-stage-runtime-new
.PHONY: two-stage-runtime-test two-stage-runtime-check
two-stage-runtime-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_threaded_pair_capture.py' -v

two-stage-runtime-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_two_stage_runtime.py --output "$(TWO_STAGE_RUNTIME_OUTPUT)"

PROCESS_PAIR_OUTPUT ?= outputs/evaluations/process-pair-new
.PHONY: process-pair-test process-pair-check
process-pair-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_process_pair_capture.py' -v

process-pair-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_process_pair_capture.py --output "$(PROCESS_PAIR_OUTPUT)"

CAPTURE_RECOVERY_OUTPUT ?= outputs/evaluations/capture-recovery-new
.PHONY: capture-recovery-test capture-recovery-check
capture-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_recovery.py' -v

capture-recovery-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_recovery.py --output "$(CAPTURE_RECOVERY_OUTPUT)"

CAPTURE_TIMING_OUTPUT ?= outputs/evaluations/capture-timing-new
.PHONY: capture-timing-test capture-timing-check
capture-timing-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_timing.py' -v
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_process_pair_capture.py' -v

capture-timing-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_timing.py --output "$(CAPTURE_TIMING_OUTPUT)"

SCHEDULED_CAPTURE_OUTPUT ?= outputs/evaluations/scheduled-capture-new
.PHONY: scheduled-capture-test scheduled-capture-evaluate
scheduled-capture-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_scheduled_pair_capture.py' -v

scheduled-capture-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_scheduled_capture.py --output "$(SCHEDULED_CAPTURE_OUTPUT)"

RESERVED_TWO_STAGE_OUTPUT ?= outputs/evaluations/reserved-two-stage-new
.PHONY: reserved-two-stage-test reserved-two-stage-check
reserved-two-stage-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_reserved_two_stage.py' -v

reserved-two-stage-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_reserved_two_stage.py --output "$(RESERVED_TWO_STAGE_OUTPUT)"

RECOVERY_HANDOFF_OUTPUT ?= outputs/evaluations/recovery-handoff-new
.PHONY: recovery-handoff-test recovery-handoff-check
recovery-handoff-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_recent_evidence_handoff.py' -v
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_recovery.py' -v

recovery-handoff-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_recovery_handoff.py --output "$(RECOVERY_HANDOFF_OUTPUT)"

EVIDENCE_INBOX_OUTPUT ?= outputs/evaluations/evidence-inbox-new
.PHONY: evidence-inbox-test evidence-inbox-check
evidence-inbox-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_evidence_inbox.py' -v

evidence-inbox-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_evidence_inbox.py --output "$(EVIDENCE_INBOX_OUTPUT)"

EVIDENCE_LEDGER_OUTPUT ?= outputs/evaluations/evidence-ledger-new
.PHONY: evidence-ledger-test evidence-ledger-check
evidence-ledger-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_evidence_ledger.py' -v

evidence-ledger-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_evidence_ledger.py --output "$(EVIDENCE_LEDGER_OUTPUT)"

INDEXED_EVIDENCE_OUTPUT ?= outputs/evaluations/indexed-evidence-ledger-new
.PHONY: indexed-evidence-test indexed-evidence-check
indexed-evidence-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_*evidence*.py' -v

indexed-evidence-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_indexed_evidence_ledger.py --output "$(INDEXED_EVIDENCE_OUTPUT)"

EVIDENCE_CHECKPOINT_OUTPUT ?= outputs/evaluations/evidence-checkpoint-new
.PHONY: evidence-checkpoint-test evidence-checkpoint-check
evidence-checkpoint-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_*evidence*.py' -v

evidence-checkpoint-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_evidence_checkpoint.py --output "$(EVIDENCE_CHECKPOINT_OUTPUT)"

CHECKPOINT_STORE_OUTPUT ?= outputs/evaluations/checkpoint-store-new
.PHONY: checkpoint-store-test checkpoint-store-check
checkpoint-store-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_checkpoint_store.py' -v
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_*evidence*.py' -v

checkpoint-store-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_checkpoint_store.py --output "$(CHECKPOINT_STORE_OUTPUT)"

CHECKPOINT_CONTENTION_OUTPUT ?= outputs/evaluations/checkpoint-contention-new
.PHONY: checkpoint-contention-check
checkpoint-contention-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_checkpoint_contention.py --output "$(CHECKPOINT_CONTENTION_OUTPUT)"

.PHONY: evidence-audit-test
evidence-audit-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_evidence_audit.py' -v

BIDIRECTIONAL_AUDIT_OUTPUT ?= outputs/evaluations/bidirectional-audit-new
.PHONY: bidirectional-audit-check
bidirectional-audit-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_bidirectional_audit.py --output "$(BIDIRECTIONAL_AUDIT_OUTPUT)"

EVIDENCE_SEMANTICS_OUTPUT ?= outputs/evaluations/evidence-semantics-new
.PHONY: evidence-semantics-check
evidence-semantics-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_evidence_semantics.py --output "$(EVIDENCE_SEMANTICS_OUTPUT)"

CHECKPOINT_COVERAGE_OUTPUT ?= outputs/evaluations/checkpoint-coverage-new
.PHONY: checkpoint-coverage-check
checkpoint-coverage-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_checkpoint_coverage.py --output "$(CHECKPOINT_COVERAGE_OUTPUT)"

VERIFIED_PUBLICATION_OUTPUT ?= outputs/evaluations/verified-publication-new
.PHONY: verified-publication-check verified-publication-test
verified-publication-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_verified_publication.py --output "$(VERIFIED_PUBLICATION_OUTPUT)"
verified-publication-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_verified_publication.py' -v

REVIEWED_PUBLICATION_OUTPUT ?= outputs/evaluations/reviewed-publication-new
.PHONY: reviewed-publication-check reviewed-publication-test
reviewed-publication-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_reviewed_publication.py --output "$(REVIEWED_PUBLICATION_OUTPUT)"
reviewed-publication-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_reviewed_publication.py' -v

.PHONY: checkpoint-cli-test
checkpoint-cli-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_checkpoint_cli.py' -v

PUBLICATION_RECEIPT_OUTPUT ?= outputs/evaluations/publication-receipt-new
.PHONY: publication-receipt-check publication-receipt-test
publication-receipt-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_publication_receipt.py --output "$(PUBLICATION_RECEIPT_OUTPUT)"
publication-receipt-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_publication_receipt.py' -v

CAPTURE_PUBLICATION_OUTPUT ?= outputs/evaluations/capture-publication-new
.PHONY: capture-publication-check
capture-publication-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_publication.py --output "$(CAPTURE_PUBLICATION_OUTPUT)"

CAPTURE_OWNER_EXIT_OUTPUT ?= outputs/evaluations/capture-owner-exit-new
.PHONY: capture-owner-exit-check
capture-owner-exit-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_owner_exit.py --output "$(CAPTURE_OWNER_EXIT_OUTPUT)"

OWNER_WATCHDOG_OUTPUT ?= outputs/evaluations/owner-watchdog-new
.PHONY: owner-watchdog-check owner-watchdog-test
owner-watchdog-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_owner_watchdog.py --output "$(OWNER_WATCHDOG_OUTPUT)"
owner-watchdog-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_owner_watchdog.py' -v

CAPTURE_SUPERVISOR_OUTPUT ?= outputs/evaluations/capture-supervisor-new
.PHONY: capture-supervisor-check capture-supervisor-test
capture-supervisor-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_supervisor.py --output "$(CAPTURE_SUPERVISOR_OUTPUT)"
capture-supervisor-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_supervisor.py' -v

SUPERVISED_CAPTURE_OUTPUT ?= outputs/evaluations/supervised-capture-new
.PHONY: supervised-capture-check supervised-capture-test
supervised-capture-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_supervised_capture.py --output "$(SUPERVISED_CAPTURE_OUTPUT)"
supervised-capture-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_supervised_capture.py' -v

SUPERVISOR_LOSS_OUTPUT ?= outputs/evaluations/supervisor-loss-new
.PHONY: supervisor-loss-check supervisor-lifeline-test
supervisor-loss-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_supervisor_loss.py --output "$(SUPERVISOR_LOSS_OUTPUT)"
supervisor-lifeline-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_supervisor_lifeline.py' -v

CAPTURE_RUNTIME_LIMIT_OUTPUT ?= outputs/evaluations/capture-runtime-limit-new
.PHONY: capture-runtime-limit-check capture-runtime-limit-test
capture-runtime-limit-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_capture_runtime_limit.py --output "$(CAPTURE_RUNTIME_LIMIT_OUTPUT)"
capture-runtime-limit-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_runtime_limit.py' -v

SUPERVISED_RECOVERY_OUTPUT ?= outputs/evaluations/supervised-recovery-new
.PHONY: supervised-recovery-check supervised-recovery-test
supervised-recovery-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_supervised_recovery.py --output "$(SUPERVISED_RECOVERY_OUTPUT)"
supervised-recovery-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_supervised_recovery.py' -v

RECOVERY_SPIN_OUTPUT ?= outputs/evaluations/recovery-spin-new
.PHONY: recovery-spin-check capture-spin-test
recovery-spin-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_recovery_spin.py --output "$(RECOVERY_SPIN_OUTPUT)"
capture-spin-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_capture_spin.py' -v

WAIT_COST_OUTPUT ?= outputs/evaluations/wait-cost-new
.PHONY: wait-cost-check wait-metrics-test
wait-cost-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_wait_cost.py --output "$(WAIT_COST_OUTPUT)"
wait-metrics-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_wait_metrics.py' -v

FIXED_WAIT_PROBE_OUTPUT ?= outputs/evaluations/fixed-wait-probe-new
.PHONY: fixed-wait-probe-check fixed-wait-probe-test
fixed-wait-probe-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_fixed_wait_probe.py --output "$(FIXED_WAIT_PROBE_OUTPUT)"
fixed-wait-probe-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_fixed_wait_probe.py' -v

WAIT_UNDER_LOAD_OUTPUT ?= outputs/evaluations/wait-under-load-new
.PHONY: wait-under-load-check bounded-cpu-load-test
wait-under-load-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_wait_under_load.py --output "$(WAIT_UNDER_LOAD_OUTPUT)"
bounded-cpu-load-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_bounded_cpu_load.py' -v

BALANCED_WAIT_OUTPUT ?= outputs/evaluations/balanced-wait-new
.PHONY: balanced-wait-check balanced-wait-test
balanced-wait-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_balanced_wait_campaign.py --output "$(BALANCED_WAIT_OUTPUT)"
balanced-wait-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_balanced_wait_campaign.py' -v

WAIT_CPU_BUDGET_OUTPUT ?= outputs/evaluations/wait-cpu-budget-new
.PHONY: wait-cpu-budget-check wait-cpu-budget-test
wait-cpu-budget-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_wait_cpu_budget.py --output "$(WAIT_CPU_BUDGET_OUTPUT)"
wait-cpu-budget-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_wait_cpu_budget.py' -v

RECOVERY_WAIT_BUDGET_OUTPUT ?= outputs/evaluations/recovery-wait-budget-new
.PHONY: recovery-wait-budget-check recovery-wait-budget-test
recovery-wait-budget-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_recovery_wait_budget.py --output "$(RECOVERY_WAIT_BUDGET_OUTPUT)"
recovery-wait-budget-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_recovery_wait_budget -v

PERSISTENT_WAIT_BUDGET_OUTPUT ?= outputs/evaluations/persistent-wait-budget-new
.PHONY: persistent-wait-budget-check wait-budget-store-test
persistent-wait-budget-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_persistent_wait_budget.py --output "$(PERSISTENT_WAIT_BUDGET_OUTPUT)"
wait-budget-store-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_wait_budget_store -v

PERSISTENT_RECOVERY_OUTPUT ?= outputs/evaluations/persistent-recovery-new
.PHONY: persistent-recovery-check persistent-recovery-test
persistent-recovery-check:
	PYTHONPATH=src:. .venv/bin/python scripts/check_persistent_recovery.py --output "$(PERSISTENT_RECOVERY_OUTPUT)"
persistent-recovery-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_persistent_recovery -v

.PHONY: wait-budget-identity-test
wait-budget-identity-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_wait_budget_identity -v

.PHONY: wait-budget-checkpoint-test
wait-budget-checkpoint-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_wait_budget_checkpoint -v

.PHONY: reviewed-wait-budget-test
reviewed-wait-budget-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_reviewed_wait_budget -v

.PHONY: reviewed-recovery-test
reviewed-recovery-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_reviewed_recovery -v

.PHONY: wait-budget-lookup-test
wait-budget-lookup-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_wait_budget_lookup -v

.PHONY: budget-start-intent-test
budget-start-intent-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_budget_start_intent -v

.PHONY: intent-lookup-cli-test
intent-lookup-cli-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_intent_lookup_cli -v

.PHONY: budget-recovery-audit-test
budget-recovery-audit-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_budget_recovery_audit -v

.PHONY: budget-snapshot-lookup-test
budget-snapshot-lookup-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_budget_snapshot_lookup -v

.PHONY: grouped-budget-audit-test
grouped-budget-audit-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_grouped_budget_audit -v

.PHONY: recovery-json-test
recovery-json-test:
	PYTHONPATH=src:.:tests/physics .venv/bin/python -m unittest test_recovery_json -v

.PHONY: runtime-confirmation-test
runtime-confirmation-test:
	PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_runtime*.py' -v

CONFIRMATION_FAULTS_OUTPUT ?= outputs/evaluations/confirmation-faults-new
.PHONY: confirmation-faults-evaluate confirmation-faults-test
confirmation-faults-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_confirmation_faults.py --output "$(CONFIRMATION_FAULTS_OUTPUT)"
confirmation-faults-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_confirmation_fault_matrix -v

CONFIRMATION_STRESS_OUTPUT ?= outputs/evaluations/confirmation-stress-new
.PHONY: confirmation-stress-evaluate confirmation-stress-test
confirmation-stress-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_confirmation_stress.py --output "$(CONFIRMATION_STRESS_OUTPUT)"
confirmation-stress-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_confirmation_stress -v

WITNESS_STRESS_OUTPUT ?= outputs/evaluations/witness-stress-new
.PHONY: witness-stress-evaluate witness-stress-test
witness-stress-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_witness_stress.py --output "$(WITNESS_STRESS_OUTPUT)"
witness-stress-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_witness_stress -v

.PHONY: process-witness-test
process-witness-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_process_witness -v

.PHONY: task-budget-experiment-test
task-budget-experiment-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_task_budget_experiment -v

.PHONY: admission-budget-experiment-test
admission-budget-experiment-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_admission_budget_experiment -v

.PHONY: budget-drift-test
budget-drift-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_budget_drift -v

.PHONY: validated-budget-recovery-test
validated-budget-recovery-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_validated_recalibration test_budget_recalibration -v

.PHONY: budget-checkpoint-test
budget-checkpoint-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_budget_checkpoint -v

.PHONY: checkpointed-runtime-test
checkpointed-runtime-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_checkpointed_runtime test_budget_checkpoint -v

.PHONY: checkpoint-outcome-test
checkpoint-outcome-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_checkpoint_outcome test_checkpointed_runtime -v

.PHONY: operation-receipt-test
operation-receipt-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_operation_receipt test_checkpoint_outcome -v

.PHONY: operation-admin-test
operation-admin-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_operation_admin test_operation_receipt -v

.PHONY: operation-inventory-test
operation-inventory-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_operation_inventory test_operation_admin -v

.PHONY: operation-snapshot-test
operation-snapshot-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_operation_snapshot test_operation_inventory -v

.PHONY: snapshot-diff-test
snapshot-diff-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_snapshot_diff test_operation_snapshot -v

.PHONY: snapshot-source-test
snapshot-source-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_snapshot_source test_snapshot_diff -v

.PHONY: operational-lifecycle-test
operational-lifecycle-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_operational_lifecycle -v

.PHONY: crash-boundaries-test
crash-boundaries-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_crash_boundaries -v

.PHONY: budget-recalibration-cli-test
budget-recalibration-cli-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_recalibration_status test_budget_recalibration_cli test_validated_recalibration test_budget_checkpoint -v

.PHONY: budget-recalibration-plan-test
budget-recalibration-plan-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_recalibration_diagnosis test_recalibration_plan_status test_recalibration_plan test_recalibration_status test_budget_recalibration_cli -v

.PHONY: recalibration-lifecycle-test
recalibration-lifecycle-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_recalibration_lifecycle -v

.PHONY: recalibration-evidence-test
recalibration-evidence-test:
	PYTHONPATH=src:.:tests .venv/bin/python -m unittest test_recalibration_stage_results test_recalibration_evidence test_recalibration_lifecycle -v

CI_PYTHON ?= .venv/bin/python
.PHONY: ci-test ci-lint
ci-test:
	PYTHONPATH=src:.:tests:tests/physics $(CI_PYTHON) -m unittest $(shell cat config/ci-core-tests.txt)

ci-lint:
	$(CI_PYTHON) -m ruff check src/embodied_agent scripts tests
	$(CI_PYTHON) -m ruff format --check src/embodied_agent scripts tests

CI_REPORT_DIR ?= outputs/ci/test-results
.PHONY: ci-report
ci-report:
	PYTHONPATH=src:.:tests:tests/physics $(CI_PYTHON) scripts/run_core_ci.py --output $(CI_REPORT_DIR)

GRASP_RETRY_OUTPUT ?= outputs/evaluations/grasp-retry
.PHONY: grasp-retry-test grasp-retry-evaluate
grasp-retry-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_grasp_retry.py' -v

grasp-retry-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_grasp_retry.py --output "$(GRASP_RETRY_OUTPUT)"

.PHONY: grasp-retry-validate
grasp-retry-validate:
	PYTHONPATH=src:. .venv/bin/python scripts/validate_grasp_retry.py --training "$(GRASP_RETRY_OUTPUT)/training.json" --output "$(GRASP_RETRY_OUTPUT)/continuous.json"

ACTIVE_RETRY_OUTPUT ?= outputs/evaluations/active-retry
.PHONY: active-retry-test active-retry-evaluate
active-retry-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_active_retry.py' -v

active-retry-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_active_retry.py --training "$(GRASP_RETRY_OUTPUT)/training.json" --output "$(ACTIVE_RETRY_OUTPUT)"

TACTILE_RETRY_OUTPUT ?= outputs/evaluations/tactile-retry
.PHONY: tactile-retry-test tactile-retry-evaluate
tactile-retry-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_tactile_retry.py' -v

tactile-retry-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_tactile_retry.py --output "$(TACTILE_RETRY_OUTPUT)"

GUIDED_RETRY_OUTPUT ?= outputs/evaluations/guided-retry
.PHONY: guided-retry-test guided-retry-evaluate
guided-retry-test:
	PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/physics -p 'test_guided_retry.py' -v

guided-retry-evaluate:
	PYTHONPATH=src:. .venv/bin/python scripts/evaluate_guided_retry.py --output "$(GUIDED_RETRY_OUTPUT)"
