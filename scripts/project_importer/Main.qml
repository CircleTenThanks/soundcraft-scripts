pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../common/components"

ApplicationWindow {
    id: window

    property int activeStackIndex: 0
    property string currentMenuCategory: "1. セッション・素材管理"
    property string currentMenuDesc: "FLAC/MIDI/動画のマルチ取り込み、トラック名編集、音源・プリセット・初期音量設定を行います。"
    property string currentMenuId: "import"
    property var currentMenuTags: []
    property string currentMenuTitle: "素材インポート＆音源設定"
    property var currentNextMenus: []
    property bool sidebarVisible: true

    required property var analyticsBridge
    required property var arrangeBridge
    required property var bridge
    required property var chordBridge
    required property var datasetBridge
    required property var melodyBassBridge
    required property var musicXmlBridge
    required property var quantizeBridge
    required property var splitBridge
    required property var syncBridge
    required property var tempoBridge
    required property var transcribeBridge
    required property var velocityBridge

    function selectMenu(menuId) {
        const stackMap = {
            "import": 0,
            "tempo": 1,
            "transcribe": 2,
            "midi_scale": 3,
            "sync": 4,
            "split": 5,
            "quantize": 6,
            "chord": 7,
            "dataset": 8,
            "arrange_gen": 9,
            "melody_bass": 10,
            "velocity_apply": 11,
            "musicxml_export": 12,
            "log_analytics": 13
        };
        const items = window.bridge.menuItems || [];
        let found = null;
        for (let i = 0; i < items.length; ++i) {
            if (items[i].id === menuId) {
                found = items[i];
                break;
            }
        }
        window.currentMenuId = menuId;
        window.currentNextMenus = window.bridge.nextMenusFor(menuId);
        window.bridge.saveActiveMenu(menuId);
        if (found) {
            window.currentMenuTitle = found.title || menuId;
            window.currentMenuCategory = found.category || "";
            window.currentMenuDesc = found.description || "";
            window.currentMenuTags = found.tags || [];
        }
        window.bridge.logUiAction("Main", "menu_change", menuId + ":" + window.currentMenuTitle);
        if (stackMap[menuId] !== undefined) {
            window.activeStackIndex = stackMap[menuId];
        } else {
            window.activeStackIndex = 14;
        }
        if (menuId === "tempo") {
            window.tempoBridge.refreshTracks();
        } else if (menuId === "transcribe") {
            window.transcribeBridge.refreshTracks();
        } else if (menuId === "midi_scale" || menuId === "sync") {
            window.syncBridge.refreshTracks();
        } else if (menuId === "split") {
            window.splitBridge.refreshTracks();
        } else if (menuId === "quantize") {
            window.quantizeBridge.refreshTracks();
        } else if (menuId === "chord") {
            window.chordBridge.refreshTracks();
        } else if (menuId === "dataset") {
            window.datasetBridge.refreshSessionAndStats();
        } else if (menuId === "arrange_gen") {
            window.arrangeBridge.refreshSessionAndPresets();
        } else if (menuId === "melody_bass") {
            window.melodyBassBridge.refreshTracks();
        } else if (menuId === "velocity_apply") {
            window.velocityBridge.refreshTracks();
        } else if (menuId === "musicxml_export") {
            window.musicXmlBridge.refreshTracks();
        } else if (menuId === "log_analytics") {
            window.analyticsBridge.refreshStats();
        }
    }

    height: 840
    minimumHeight: 680
    minimumWidth: 820
    title: "SoundCraft 統合制作スタジオ (project_importer)"
    visible: true
    width: 1120

    Component.onCompleted: {
        const savedId = String(window.bridge.activeMenuId || "import");
        window.selectMenu(savedId);
        startupRestoreTimer.start();
    }

    function isTextInputFocused() {
        const item = window.activeFocusItem;
        if (!item) {
            return false;
        }
        const name = String(item);
        return name.indexOf("TextInput") >= 0 || name.indexOf("TextField") >= 0 || name.indexOf("TextArea") >= 0 || name.indexOf("TextEdit") >= 0;
    }

    Shortcut {
        context: Qt.ApplicationShortcut
        enabled: window.bridge.canUndoCurrentMenu && !window.isTextInputFocused()
        sequences: [StandardKey.Undo]
        onActivated: window.bridge.undoActiveMenu()
    }

    Shortcut {
        context: Qt.ApplicationShortcut
        enabled: window.bridge.canRedoCurrentMenu && !window.isTextInputFocused()
        sequences: [StandardKey.Redo, "Ctrl+Y", "Ctrl+Shift+Z"]
        onActivated: window.bridge.redoActiveMenu()
    }

    Timer {
        id: startupRestoreTimer

        interval: 10
        repeat: false
        onTriggered: window.bridge.startStartupRestore()
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 8

            Button {
                ToolTip.delay: 300
                ToolTip.text: window.sidebarVisible ? "メニューを折りたたむ" : "メニューを展開する"
                ToolTip.visible: hovered
                display: AbstractButton.IconOnly
                icon.color: palette.buttonText
                icon.height: 18
                icon.source: "../common/icons/menu.svg"
                icon.width: 18
                implicitHeight: 30
                implicitWidth: 32
                onClicked: {
                    window.sidebarVisible = !window.sidebarVisible;
                    window.bridge.logUiAction("Main", "toggleSidebar", String(window.sidebarVisible));
                }
            }

            Label {
                font.bold: true
                font.pixelSize: 14
                text: window.currentMenuTitle
            }

            Button {
                id: copyMenuTitleBtn

                property bool copiedNotice: false

                Timer {
                    id: copiedResetTimer

                    interval: 1500
                    onTriggered: copyMenuTitleBtn.copiedNotice = false
                }

                ToolTip.delay: 150
                ToolTip.text: copyMenuTitleBtn.copiedNotice ? "コピーしました" : "機能名をクリップボードにコピー"
                ToolTip.visible: hovered || copyMenuTitleBtn.copiedNotice
                display: AbstractButton.IconOnly
                icon.color: palette.buttonText
                icon.height: 15
                icon.source: "../common/icons/content_copy.svg"
                icon.width: 15
                implicitHeight: 26
                implicitWidth: 28
                onClicked: {
                    window.bridge.copyTextToClipboard(window.currentMenuTitle);
                    copyMenuTitleBtn.copiedNotice = true;
                    copiedResetTimer.restart();
                }
            }

            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                elide: Text.ElideRight
                font.pixelSize: 11
                opacity: 0.72
                text: window.currentMenuDesc
            }

            Button {
                id: globalUndoBtn

                ToolTip.delay: 250
                ToolTip.text: window.bridge.canUndoCurrentMenu ? ("元に戻す: " + window.bridge.undoCurrentMenuLabel + " (Cmd/Ctrl+Z)") : "元に戻せる操作はありません"
                ToolTip.visible: hovered
                enabled: window.bridge.canUndoCurrentMenu
                icon.color: palette.buttonText
                icon.height: 16
                icon.source: "../common/icons/undo.svg"
                icon.width: 16
                implicitHeight: 28
                text: "元に戻す"
                onClicked: window.bridge.undoActiveMenu()
            }

            Button {
                id: globalRedoBtn

                ToolTip.delay: 250
                ToolTip.text: window.bridge.canRedoCurrentMenu ? ("進める: " + window.bridge.redoCurrentMenuLabel + " (Cmd/Ctrl+Shift+Z)") : "やり直せる操作はありません"
                ToolTip.visible: hovered
                enabled: window.bridge.canRedoCurrentMenu
                icon.color: palette.buttonText
                icon.height: 16
                icon.source: "../common/icons/redo.svg"
                icon.width: 16
                implicitHeight: 28
                text: "進める"
                onClicked: window.bridge.redoActiveMenu()
            }
        }

        Rectangle {
            id: startupBanner

            Layout.fillWidth: true
            border.color: "#334155"
            border.width: 1
            color: "#1e293b"
            implicitHeight: 34
            radius: 4
            visible: window.bridge.startupRestoring

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 10
                anchors.rightMargin: 10
                spacing: 8

                BusyIndicator {
                    implicitHeight: 18
                    implicitWidth: 18
                    running: window.bridge.startupRestoring
                }

                Label {
                    color: "#e2e8f0"
                    font.bold: true
                    font.pixelSize: 12
                    text: window.bridge.startupStatusMessage
                }

                ProgressBar {
                    Layout.fillWidth: true
                    from: 0.0
                    to: 1.0
                    value: window.bridge.startupProgress

                    Behavior on value {
                        NumberAnimation {
                            duration: 160
                            easing.type: Easing.OutCubic
                        }
                    }
                }

                Label {
                    color: "#94a3b8"
                    font.pixelSize: 11
                    text: Math.round(window.bridge.startupProgress * 100) + "%"
                }
            }
        }

        RowLayout {
            Layout.fillHeight: true
            Layout.fillWidth: true
            spacing: 10

            AppNavigationMenu {
                id: navMenu

                Layout.fillHeight: true
                Layout.preferredWidth: 235
                currentMenuId: window.currentMenuId
                menuItems: window.bridge.menuItems
                visible: window.sidebarVisible
                onMenuSelected: function (menuId) {
                    window.selectMenu(menuId);
                }
                onSearchLogged: function (query, hitCount, selectedMenuId) {
                    window.bridge.logMenuSearch(query, hitCount, selectedMenuId);
                }
            }

            ColumnLayout {
                Layout.fillHeight: true
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: 0
                spacing: 8

                StackLayout {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    currentIndex: window.activeStackIndex

                    ColumnLayout {
                        spacing: 10

                        GroupBox {
                            Layout.fillWidth: true
                            title: "SoundCraft 接続設定"

                            RowLayout {
                                anchors.fill: parent
                                spacing: 8

                                Label {
                                    text: "Control Port:"
                                }

                                SpinBox {
                                    id: portSpin

                                    editable: true
                                    enabled: !window.bridge.busy
                                    from: 1
                                    to: 65535
                                    value: window.bridge.port
                                    onValueModified: window.bridge.port = portSpin.value
                                }

                                Item {
                                    Layout.fillWidth: true
                                }

                                Button {
                                    enabled: !window.bridge.busy
                                    text: "前回設定を初期化"
                                    onClicked: window.bridge.resetSavedUiState()
                                }

                                Button {
                                    enabled: !window.bridge.busy
                                    text: "SoundCraft 起動 / 再起動"
                                    onClicked: window.bridge.restartSoundCraft()
                                }
                            }
                        }

                        GroupBox {
                            Layout.fillHeight: true
                            Layout.fillWidth: true
                            title: "素材ファイル・トラック名指定（音声 / MIDI / 動画対応）"

                            ColumnLayout {
                                anchors.fill: parent
                                spacing: 8

                                ScrollView {
                                    Layout.fillHeight: true
                                    Layout.fillWidth: true
                                    clip: true

                                    ColumnLayout {
                                        spacing: 10
                                        width: parent.width

                                        Repeater {
                                            model: window.bridge.mediaItems

                                            delegate: ColumnLayout {
                                                id: mediaRow

                                                required property int index
                                                required property var modelData

                                                Layout.fillWidth: true
                                                spacing: 4

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    spacing: 6

                                                    FilePickerRow {
                                                        Layout.fillWidth: true
                                                        dialogTitle: "メディアファイルを選択 (音声 / MIDI / 動画)"
                                                        enabled: !window.bridge.busy
                                                        label: "素材 " + (mediaRow.index + 1) + ":"
                                                        nameFilters: ["Supported Media (*.flac *.wav *.aiff *.aif *.mp3 *.ogg *.m4a *.aac *.opus *.mid *.midi *.mp4 *.mov *.mkv *.avi *.webm)", "Audio files (*.flac *.wav *.aiff *.aif *.mp3 *.ogg *.m4a *.aac *.opus)", "MIDI files (*.mid *.midi)", "Video files (*.mp4 *.mov *.mkv *.avi *.webm)", "All files (*)"]
                                                        path: mediaRow.modelData.path
                                                        onPathSelected: function (newPath) {
                                                            window.bridge.setMediaPath(mediaRow.index, newPath);
                                                        }
                                                    }

                                                    Label {
                                                        Layout.preferredWidth: 72
                                                        color: mediaRow.modelData.kind === "unknown" ? "#c62828" : "#444444"
                                                        font.pixelSize: 12
                                                        horizontalAlignment: Text.AlignHCenter
                                                        text: "[" + mediaRow.modelData.kindLabel + "]"
                                                    }

                                                    Button {
                                                        Layout.preferredWidth: 34
                                                        enabled: !window.bridge.busy
                                                        text: "-"
                                                        ToolTip.text: window.bridge.mediaItems.length > 1 ? "この行を削除" : "パスをクリア"
                                                        ToolTip.visible: hovered
                                                        onClicked: window.bridge.removeMediaRow(mediaRow.index)
                                                    }
                                                }

                                                RowLayout {
                                                    Layout.fillWidth: true
                                                    visible: mediaRow.modelData.summaryText.length > 0 || mediaRow.modelData.trackItems.length > 0

                                                    Item {
                                                        Layout.preferredWidth: 128
                                                    }

                                                    ColumnLayout {
                                                        Layout.fillWidth: true
                                                        spacing: 4

                                                        Label {
                                                            Layout.fillWidth: true
                                                            color: mediaRow.modelData.kind === "unknown" ? "#c62828" : "#666666"
                                                            font.pixelSize: 12
                                                            text: mediaRow.modelData.summaryText
                                                            visible: mediaRow.modelData.summaryText.length > 0
                                                            wrapMode: Text.WordWrap
                                                        }

                                                        Repeater {
                                                            model: mediaRow.modelData.trackItems

                                                            delegate: RowLayout {
                                                                id: trackNameRow

                                                                required property int index
                                                                required property var modelData

                                                                Layout.fillWidth: true
                                                                spacing: 8

                                                                Label {
                                                                    Layout.preferredWidth: 180
                                                                    color: "#555555"
                                                                    elide: Text.ElideRight
                                                                    font.pixelSize: 12
                                                                    text: trackNameRow.modelData.originalName + " →"
                                                                }

                                                                TextField {
                                                                    id: editedTrackNameField

                                                                    Layout.fillWidth: true
                                                                    enabled: !window.bridge.busy
                                                                    placeholderText: "反映後のトラック名"
                                                                    selectByMouse: true
                                                                    text: trackNameRow.modelData.editedName
                                                                    onTextEdited: window.bridge.setMediaTrackName(mediaRow.index, trackNameRow.index, editedTrackNameField.text)
                                                                }
                                                            }
                                                        }
                                                    }
                                                }
                                            }
                                        }
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true

                                    Button {
                                        enabled: !window.bridge.busy
                                        text: "+ 素材を追加"
                                        onClicked: window.bridge.addMediaRow()
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                    }
                                }
                            }
                        }

                        GroupBox {
                            Layout.fillWidth: true
                            title: "SoundCraft 反映設定（音源）"

                            ColumnLayout {
                                anchors.fill: parent
                                spacing: 8

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8

                                    Label {
                                        text: "使用音源:"
                                    }

                                    ComboBox {
                                        id: instrumentCombo

                                        Layout.fillWidth: true
                                        currentIndex: window.bridge.selectedInstrumentIndex
                                        enabled: !window.bridge.busy
                                        model: window.bridge.instrumentLabels
                                        onActivated: function (index) {
                                            window.bridge.selectedInstrumentIndex = index;
                                        }
                                    }

                                    Button {
                                        enabled: !window.bridge.busy && window.bridge.selectedInstrumentIndex > 0
                                        text: "全 MIDI トラックに適用"
                                        onClicked: window.bridge.applyInstrumentToExistingTracks()
                                    }

                                    Button {
                                        enabled: !window.bridge.busy
                                        text: "音源一覧を更新"
                                        onClicked: window.bridge.refreshInstruments()
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 12

                                    Label {
                                        text: "初期音量 - 音声 (dB):"
                                    }

                                    SpinBox {
                                        id: audioVolSpin

                                        enabled: !window.bridge.busy
                                        from: -60
                                        to: 12
                                        value: Math.round(window.bridge.audioVolumeDb)
                                        onValueModified: window.bridge.audioVolumeDb = audioVolSpin.value
                                    }

                                    Label {
                                        text: "MIDI (dB):"
                                    }

                                    SpinBox {
                                        id: midiVolSpin

                                        enabled: !window.bridge.busy
                                        from: -60
                                        to: 12
                                        value: Math.round(window.bridge.midiVolumeDb)
                                        onValueModified: window.bridge.midiVolumeDb = midiVolSpin.value
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true

                                    Button {
                                        id: togglePresetSaveBtn

                                        property bool expanded: false

                                        flat: true
                                        icon.color: palette.buttonText
                                        icon.height: 14
                                        icon.source: expanded ? "../common/icons/chevron_down.svg" : "../common/icons/chevron_right.svg"
                                        icon.width: 14
                                        text: expanded ? "音色プリセットを新規保存 (隠す)" : "音色プリセットを新規保存..."
                                        onClicked: expanded = !expanded
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                    }
                                }

                                RowLayout {
                                    Layout.fillWidth: true
                                    spacing: 8
                                    visible: togglePresetSaveBtn.expanded

                                    Label {
                                        text: "保存元トラック:"
                                    }

                                    ComboBox {
                                        id: saveTrackCombo

                                        Layout.preferredWidth: 200
                                        currentIndex: window.bridge.selectedSaveTrackIndex
                                        enabled: !window.bridge.busy
                                        model: window.bridge.sessionTrackLabels
                                        onActivated: function (index) {
                                            window.bridge.selectedSaveTrackIndex = index;
                                        }
                                    }

                                    TextField {
                                        id: presetNameField

                                        Layout.fillWidth: true
                                        enabled: !window.bridge.busy
                                        placeholderText: "プリセット名 (例: ivory_piano)"
                                        selectByMouse: true
                                        text: window.bridge.presetSaveName
                                        onTextEdited: window.bridge.presetSaveName = presetNameField.text
                                    }

                                    Button {
                                        enabled: !window.bridge.busy
                                        text: "プリセット保存"
                                        onClicked: window.bridge.saveCurrentTrackPreset()
                                    }
                                }
                            }
                        }

                        RowLayout {
                            Layout.fillWidth: true
                            spacing: 12

                            BusyIndicator {
                                Layout.preferredHeight: 28
                                Layout.preferredWidth: 28
                                running: window.bridge.busy
                                visible: window.bridge.busy
                            }

                            Item {
                                Layout.fillWidth: true
                            }

                            Button {
                                enabled: !window.bridge.busy
                                highlighted: true
                                text: window.bridge.busy ? "反映中..." : "SoundCraft に反映"
                                onClicked: window.bridge.applyToSoundCraft()
                            }
                        }
                    }

                    TempoAnalysisView {
                        bridge: window.bridge
                        tempoBridge: window.tempoBridge
                    }

                    AudioToMidiView {
                        transcribeBridge: window.transcribeBridge
                    }

                    MidiScaleView {
                        syncBridge: window.syncBridge
                    }

                    TrackSyncView {
                        syncBridge: window.syncBridge
                    }

                    HandSplitView {
                        splitBridge: window.splitBridge
                    }

                    MidiQuantizeView {
                        quantizeBridge: window.quantizeBridge
                    }

                    ChordAnalysisView {
                        chordBridge: window.chordBridge
                    }

                    DatasetManagerView {
                        datasetBridge: window.datasetBridge
                    }

                    ArrangeGeneratorView {
                        arrangeBridge: window.arrangeBridge
                    }

                    MelodyBassView {
                        melodyBassBridge: window.melodyBassBridge
                    }

                    VelocityApplyView {
                        velocityBridge: window.velocityBridge
                    }

                    MusicXmlExportView {
                        musicXmlBridge: window.musicXmlBridge
                    }

                    LogAnalyticsView {
                        analyticsBridge: window.analyticsBridge
                    }

                    PlaceholderView {
                        categoryName: window.currentMenuCategory
                        descriptionText: window.currentMenuDesc
                        tags: window.currentMenuTags
                        titleText: window.currentMenuTitle
                    }
                }

                NextMenuLinksBar {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredWidth: 0
                    nextMenus: window.currentNextMenus
                    onMenuSelected: function (menuId) {
                        window.selectMenu(menuId);
                    }
                }

                LogPanel {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.preferredHeight: 145
                    Layout.preferredWidth: 0
                    logText: window.bridge.logText
                    onClearRequested: window.bridge.clearLog()
                }
            }
        }
    }
}
