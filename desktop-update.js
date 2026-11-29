// Restore the official resources and signature before launching the updater.
async function quitAndInstall() {
    if (installingUpdate) return;
    installingUpdate = true;
    let scheduled = false;
    const window = (0, utils_1.getFocusedHubWindow)() ?? (0, utils_1.getHubWindows)()[0];
    const show = options => window && !window.isDestroyed()
        ? electron_1.dialog.showMessageBox(window, options)
        : electron_1.dialog.showMessageBox(options);

    try {
        const { response } = await show({
            type: "question",
            title: "用官方版更新",
            message: "恢复官方英文版后更新？",
            detail: "请先保存工作。确认后会退出 Antigravity，在同一个应用里恢复英文，然后重新打开。更新后可再次切换中文。",
            buttons: ["恢复英文并打开", "取消"],
            defaultId: 1,
            cancelId: 1,
        });
        if (response !== 0) return;

        const { bundle, command, commandHash, script, scriptHash } = officialUpdateSource;
        if (electron_1.app.getAppPath() !== path.join(bundle, "Contents", "Resources", "app.asar")) {
            throw new Error("Antigravity installation path changed");
        }
        const { readFile } = require("node:fs/promises");
        const { createHash } = require("node:crypto");
        for (const [file, expected] of [[command, commandHash], [script, scriptHash]]) {
            const actual = createHash("sha256").update(await readFile(file)).digest("hex");
            if (actual !== expected) throw new Error("Language switch script changed");
        }
        const execFile = require("node:util").promisify(child_process_1.execFile);
        await execFile("/usr/bin/open", ["-a", "/System/Applications/Utilities/Terminal.app", command],
            { timeout: 10000 });
        scheduled = true;
        // The update prompt already confirmed a normal quit. Let the app clean up.
        (0, utils_1.setShowQuitConfirmation)(false);
        electron_1.app.quit();
    } catch (error) {
        console.error("[Antigravity localization] Could not start language restoration:", error.message);
        await show({
            type: "error",
            title: "需要手动恢复英文",
            message: "请退出 Antigravity，再双击脚本包内的「一键恢复英文.command」。",
            detail: "恢复后，在打开的 Antigravity 里检查更新。",
            buttons: ["好"],
        });
    } finally {
        if (!scheduled) installingUpdate = false;
    }
}
