pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

ScrollView {
    id: root

    property bool autoFollow: false
    property real durationSec: 0.0
    property real edgeMarginPx: 14.0
    property real playheadSec: 0.0

    function syncContentWidth() {
        const flick = root.contentItem as Flickable;
        if (!flick) {
            return 0;
        }
        const viewW = root.availableWidth > 0 ? root.availableWidth : root.width;
        let innerW = 0;
        if (flick.contentItem && flick.contentItem.children.length > 0) {
            innerW = flick.contentItem.children[0].width;
        }
        const totalW = innerW > 0 ? Math.max(viewW, innerW) : Math.max(viewW, flick.contentWidth);
        if (totalW > 0 && Math.abs(flick.contentWidth - totalW) > 0.5) {
            flick.contentWidth = totalW;
            const maxX = Math.max(0, totalW - viewW);
            if (flick.contentX > maxX) {
                flick.contentX = maxX;
            }
        }
        return totalW;
    }

    function ensurePlayheadVisible() {
        const totalW = syncContentWidth();
        if (!root.autoFollow || root.durationSec <= 0) {
            return;
        }
        const flick = root.contentItem as Flickable;
        if (!flick) {
            return;
        }
        const viewW = root.availableWidth > 0 ? root.availableWidth : root.width;
        if (viewW <= 0 || totalW <= viewW + 1) {
            return;
        }
        const px = (root.playheadSec / root.durationSec) * totalW;
        const curX = flick.contentX;
        const maxX = Math.max(0, totalW - viewW);

        // 右端到達時は次のページへ送り、左端より前に戻った場合も追従して戻す
        if (px >= curX + viewW - root.edgeMarginPx) {
            flick.contentX = Math.min(maxX, Math.max(0, px - viewW * 0.08));
        } else if (px < curX) {
            flick.contentX = Math.max(0, Math.min(maxX, px - viewW * 0.08));
        }
    }

    ScrollBar.horizontal.policy: ScrollBar.AsNeeded
    ScrollBar.vertical.policy: ScrollBar.AlwaysOff
    clip: true

    Component.onCompleted: syncContentWidth()
    onAutoFollowChanged: ensurePlayheadVisible()
    onPlayheadSecChanged: ensurePlayheadVisible()
    onWidthChanged: syncContentWidth()
}
