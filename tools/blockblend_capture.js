// Optional, offline Blockbench plug-in. No sockets, file-system or shell access.
// Capture actual three.js transforms after the native Blockbench animation pass.
function captureBlockBlendPose(fps, duration, boxStride) {
    const animation = Animation.selected;
    if (!animation || Timeline.playing || AnimationController.selected ||
        Animation.all.some(other => other !== animation && other.playing)) {
        throw new Error('请先暂停时间轴，只选中并启用一个动作');
    }
    if (!Number.isFinite(fps) || fps <= 0 || !Number.isFinite(duration) || duration < 0 ||
        !Number.isInteger(boxStride) || boxStride < 0) {
        throw new Error('请检查采样帧率、时长和方块采样间隔');
    }
    const names = Group.all.map(g => g.name);
    if (!names.length || new Set(names).size !== names.length) {
        throw new Error('请使用骨骼名唯一的骨架');
    }
    const cubes = boxStride ? Cube.all : [];
    const frames = Math.ceil(duration * fps - 1e-9) + 1;
    const boxFrames = boxStride ? Math.ceil((frames-1)/boxStride) + 1 : 0;
    if (frames > 10000 || frames * names.length * 16 + boxFrames * cubes.length * 6 > 8e6) {
        throw new Error('样本过大，请缩短采样时长或降低采样帧率');
    }
    const result = {
        format: 'blockblend.pose.1', version: Blockbench.version, action: animation.name,
        fps, names, cubes: cubes.map(c => c.uuid), frames: [],
    };
    const prev = Timeline.time;
    const parser = Animator.MolangParser;
    const saved = {...parser.variables};
    try {
        parser.resetVariables();
        for (let i=0; i<frames; ++i) {
            const time = Math.min(i/fps, duration);
            Timeline.setTime(time);
            Animator.preview(true);
            Canvas.scene.updateMatrixWorld(true);
            const frame = {time, matrices: []};
            for (const bone of Group.all) bone.mesh.matrixWorld.toArray(frame.matrices, frame.matrices.length);
            if (boxStride && (i % boxStride === 0 || i === frames-1)) {
                frame.bounds = [];
                for (const cube of cubes) {
                    const box = new THREE.Box3().setFromObject(cube.mesh);
                    box.min.toArray(frame.bounds, frame.bounds.length);
                    box.max.toArray(frame.bounds, frame.bounds.length);
                }
            }
            result.frames.push(frame);
        }
    } finally {
        Timeline.setTime(prev);
        parser.resetVariables();
        Object.assign(parser.variables, saved);
        Animator.preview(true);
        parser.resetVariables();
        Object.assign(parser.variables, saved);
    }
    return result;
}

let blockBlendCaptureAction;
Plugin.register('blockblend_capture', {
    title: 'BlockBlend 姿态采样', author: 'BlockBlend', version: '0.1.0',
    description: '导出选中动作的骨骼世界矩阵与方块包围盒，用于逐帧核对 Blender 播放与导出。',
    variant: 'desktop', min_version: '5.2.0',
    onload() {
        blockBlendCaptureAction = new Action('blockblend_capture_pose', {
            name: 'BlockBlend 逐帧采样', icon: 'animation', category: 'animation',
            condition: () => !!Animation.selected,
            click() {
                new Dialog('blockblend_capture_options', {
                    title: 'BlockBlend 逐帧采样',
                    form: {
                        fps: {label: '每秒采样数', type: 'number', value: Animation.selected.snapping || 24, min: 1, max: 240},
                        duration: {label: '从零开始的时长（秒）', type: 'number', value: Animation.selected.length, min: 0},
                        stride: {label: '每几帧记录方块（0 跳过）', type: 'number', value: 12, min: 0, step: 1},
                    },
                    onConfirm({fps, duration, stride}) {
                        try {
                            const trace = captureBlockBlendPose(fps, duration, stride);
                            Blockbench.export({
                                resource_id: 'blockblend_pose', type: 'BlockBlend 姿态样本',
                                extensions: ['json'], name: trace.action + '.bbpose',
                                content: JSON.stringify(trace), savetype: 'text',
                            });
                        } catch (error) {
                            Blockbench.showMessageBox({title: '采样失败', message: String(error)});
                        }
                    }
                }).show();
            }
        });
        MenuBar.addAction(blockBlendCaptureAction, 'file.export');
    },
    onunload() { blockBlendCaptureAction?.delete(); }
});
