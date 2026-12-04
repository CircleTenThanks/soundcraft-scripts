pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Flow {
    id: bar

    default property alias extraControls: extraRow.data

    property real chordOverlayVolume: 0.75
    required property bool clickMuted
    required property real clickVolume
    required property real durationSec
    required property bool musicMuted
    required property real musicVolume
    property bool playWithChords: false
    required property real playheadSec
    required property bool playing
    property bool showChordOverlay: false

    signal chordOverlayVolumeMoved(real value)
    signal clickMuteToggled(bool checked)
    signal clickVolumeMoved(real value)
    signal musicMuteToggled(bool checked)
    signal musicVolumeMoved(real value)
    signal playWithChordsToggled(bool checked)
    signal seekToStartRequested
    signal stepBarRequested(int delta)
    signal stopPlaybackRequested
    signal togglePlaybackRequested

    function formatTime(sec) {
        const s = Math.max(0, sec);
        const mins = Math.floor(s / 60);
        const rem = s - mins * 60;
        const whole = Math.floor(rem);
        const tenths = Math.floor((rem - whole) * 10);
        return (mins < 10 ? "0" : "") + mins + ":" + (whole < 10 ? "0" : "") + whole + "." + tenths;
    }

    spacing: 8

    Shortcut {
        enabled: bar.visible && bar.durationSec > 0 && !(bar.Window.activeFocusItem instanceof TextEdit) && !(bar.Window.activeFocusItem instanceof TextInput)
        sequence: "Space"
        onActivated: bar.togglePlaybackRequested()
    }

    RowLayout {
        spacing: 3

        Button {
            ToolTip.delay: 300
            ToolTip.text: "先頭位置へ戻る"
            ToolTip.visible: hovered
            display: AbstractButton.IconOnly
            enabled: bar.durationSec > 0
            icon.color: palette.buttonText
            icon.height: 16
            icon.source: "../icons/skip_previous.svg"
            icon.width: 16
            implicitWidth: 34
            onClicked: bar.seekToStartRequested()
        }

        Button {
            ToolTip.delay: 300
            ToolTip.text: "前の小節へ移動"
            ToolTip.visible: hovered
            display: AbstractButton.IconOnly
            enabled: bar.durationSec > 0
            icon.color: palette.buttonText
            icon.height: 16
            icon.source: "../icons/fast_rewind.svg"
            icon.width: 16
            implicitWidth: 34
            onClicked: bar.stepBarRequested(-1)
        }

        Button {
            ToolTip.delay: 300
            ToolTip.text: bar.playing ? "一時停止 (Space)" : "再生 (Space)"
            ToolTip.visible: hovered
            display: AbstractButton.IconOnly
            enabled: bar.durationSec > 0
            highlighted: bar.playing
            icon.color: bar.playing ? palette.highlightedText : palette.buttonText
            icon.height: 18
            icon.source: bar.playing ? "../icons/pause.svg" : "../icons/play.svg"
            icon.width: 18
            implicitWidth: 38
            onClicked: bar.togglePlaybackRequested()
        }

        Button {
            ToolTip.delay: 300
            ToolTip.text: "停止して先頭へ戻る"
            ToolTip.visible: hovered
            display: AbstractButton.IconOnly
            enabled: bar.durationSec > 0
            icon.color: palette.buttonText
            icon.height: 16
            icon.source: "../icons/stop.svg"
            icon.width: 16
            implicitWidth: 34
            onClicked: bar.stopPlaybackRequested()
        }

        Button {
            ToolTip.delay: 300
            ToolTip.text: "次の小節へ移動"
            ToolTip.visible: hovered
            display: AbstractButton.IconOnly
            enabled: bar.durationSec > 0
            icon.color: palette.buttonText
            icon.height: 16
            icon.source: "../icons/fast_forward.svg"
            icon.width: 16
            implicitWidth: 34
            onClicked: bar.stepBarRequested(1)
        }
    }

    Label {
        font.family: Qt.platform.os === "osx" ? "Menlo" : "monospace"
        font.pixelSize: 12
        padding: 4
        text: bar.formatTime(bar.playheadSec) + " / " + bar.formatTime(bar.durationSec)
    }

    RowLayout {
        spacing: 4

        Label {
            font.pixelSize: 12
            text: "オーディオ:"
        }

        Slider {
            id: musicVolSlider

            Layout.preferredWidth: 74
            enabled: bar.durationSec > 0
            from: 0.0
            to: 1.0
            value: bar.musicVolume
            onMoved: bar.musicVolumeMoved(musicVolSlider.value)
        }

        CheckBox {
            id: musicMuteCheck

            ToolTip.delay: 300
            ToolTip.text: "オーディオをミュート"
            ToolTip.visible: hovered
            checked: bar.musicMuted
            enabled: bar.durationSec > 0
            text: "M"
            onToggled: bar.musicMuteToggled(musicMuteCheck.checked)
        }
    }

    RowLayout {
        spacing: 4

        Label {
            font.pixelSize: 12
            text: "クリック:"
        }

        Slider {
            id: clickVolSlider

            Layout.preferredWidth: 74
            enabled: bar.durationSec > 0
            from: 0.0
            to: 1.0
            value: bar.clickVolume
            onMoved: bar.clickVolumeMoved(clickVolSlider.value)
        }

        CheckBox {
            id: clickMuteCheck

            ToolTip.delay: 300
            ToolTip.text: "クリック音をミュート"
            ToolTip.visible: hovered
            checked: bar.clickMuted
            enabled: bar.durationSec > 0
            text: "M"
            onToggled: bar.clickMuteToggled(clickMuteCheck.checked)
        }
    }

    RowLayout {
        spacing: 4
        visible: bar.showChordOverlay

        CheckBox {
            id: playWithChordsCheck

            checked: bar.playWithChords
            enabled: bar.durationSec > 0
            text: "コード音:"
            onToggled: bar.playWithChordsToggled(playWithChordsCheck.checked)
        }

        Slider {
            id: chordVolSlider

            Layout.preferredWidth: 72
            enabled: bar.durationSec > 0 && bar.playWithChords
            from: 0.0
            to: 1.0
            value: bar.chordOverlayVolume
            visible: bar.playWithChords
            onMoved: bar.chordOverlayVolumeMoved(chordVolSlider.value)
        }
    }

    RowLayout {
        id: extraRow

        spacing: 8
    }
}
