pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: navRoot

    property string currentMenuId: "import"
    // menuItems: [{ id, category, title, description, tags: [string], planned: bool }]
    required property var menuItems
    property string searchText: ""
    property var collapsedCategories: ({})

    signal menuSelected(string menuId)
    signal searchLogged(string query, int hitCount, string selectedMenuId)

    function isMatch(item, q) {
        if (!q || q.length === 0)
            return true;
        const lower = q.toLowerCase();
        if ((item.title || "").toLowerCase().indexOf(lower) !== -1)
            return true;
        if ((item.category || "").toLowerCase().indexOf(lower) !== -1)
            return true;
        if ((item.description || "").toLowerCase().indexOf(lower) !== -1)
            return true;
        const tags = item.tags || [];
        for (let i = 0; i < tags.length; ++i) {
            if (String(tags[i]).toLowerCase().indexOf(lower) !== -1)
                return true;
        }
        return false;
    }

    function buildVisibleRows() {
        const q = searchField.text.trim();
        const rows = [];
        const groups = {};
        const groupOrder = [];
        let hits = 0;

        for (let i = 0; i < (navRoot.menuItems || []).length; ++i) {
            const item = navRoot.menuItems[i];
            if (!navRoot.isMatch(item, q))
                continue;
            hits += 1;
            const cat = item.category || "その他";
            if (!groups[cat]) {
                groups[cat] = [];
                groupOrder.push(cat);
            }
            groups[cat].push(item);
        }

        for (let g = 0; g < groupOrder.length; ++g) {
            const catName = groupOrder[g];
            const isCollapsed = q.length === 0 && Boolean(navRoot.collapsedCategories[catName]);
            rows.push({
                rowType: "category",
                category: catName,
                collapsed: isCollapsed,
                count: groups[catName].length
            });
            if (!isCollapsed) {
                for (let j = 0; j < groups[catName].length; ++j) {
                    const it = groups[catName][j];
                    rows.push({
                        rowType: "item",
                        id: it.id,
                        title: it.title,
                        category: catName,
                        planned: Boolean(it.planned),
                        description: it.description || "",
                        tags: it.tags || []
                    });
                }
            }
        }
        return {
            rows: rows,
            hitCount: hits
        };
    }

    function refreshModel() {
        const res = buildVisibleRows();
        navRoot._visibleRows = res.rows;
        navRoot._hitCount = res.hitCount;
    }

    property var _visibleRows: []
    property int _hitCount: 0

    Component.onCompleted: refreshModel()
    onMenuItemsChanged: refreshModel()
    onCollapsedCategoriesChanged: refreshModel()

    border.color: palette.mid
    border.width: 1
    color: palette.alternateBase
    radius: 6

    Timer {
        id: searchLogTimer

        interval: 450
        repeat: false
        onTriggered: {
            const q = searchField.text.trim();
            if (q.length > 0)
                navRoot.searchLogged(q, navRoot._hitCount, "");
        }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 8
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 4

            Image {
                Layout.preferredHeight: 16
                Layout.preferredWidth: 16
                fillMode: Image.PreserveAspectFit
                opacity: 0.7
                source: "../icons/search.svg"
            }

            TextField {
                id: searchField

                Layout.fillWidth: true
                placeholderText: "機能・タグ検索 (例: 倍率, コード, 採譜)"
                selectByMouse: true
                text: navRoot.searchText
                onTextChanged: {
                    navRoot.searchText = searchField.text;
                    navRoot.refreshModel();
                    if (searchField.text.trim().length > 0)
                        searchLogTimer.restart();
                    else
                        searchLogTimer.stop();
                }
            }

            Button {
                ToolTip.delay: 300
                ToolTip.text: "検索ワードをクリア"
                ToolTip.visible: hovered
                display: AbstractButton.IconOnly
                flat: true
                icon.color: palette.buttonText
                icon.height: 14
                icon.source: "../icons/close.svg"
                icon.width: 14
                implicitHeight: 28
                implicitWidth: 28
                visible: searchField.text.length > 0
                onClicked: {
                    searchField.text = "";
                    searchField.forceActiveFocus();
                }
            }
        }

        Label {
            Layout.fillWidth: true
            font.pixelSize: 11
            opacity: 0.75
            text: searchField.text.trim().length > 0 ? ("検索結果: " + navRoot._hitCount + " 件") : "カテゴリ別メニュー"
        }

        ListView {
            id: menuList

            Layout.fillHeight: true
            Layout.fillWidth: true
            clip: true
            model: navRoot._visibleRows
            spacing: 2

            delegate: Item {
                id: rowItem

                required property var modelData

                height: rowItem.modelData.rowType === "category" ? 28 : 34
                width: menuList.width

                Rectangle {
                    anchors.fill: parent
                    color: catMouse.containsMouse ? palette.midlight : "transparent"
                    radius: 4
                    visible: rowItem.modelData.rowType === "category"

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 4
                        anchors.rightMargin: 4
                        spacing: 4

                        Image {
                            Layout.preferredHeight: 14
                            Layout.preferredWidth: 14
                            opacity: 0.75
                            source: rowItem.modelData.collapsed ? "../icons/chevron_right.svg" : "../icons/chevron_down.svg"
                        }

                        Label {
                            Layout.fillWidth: true
                            elide: Text.ElideRight
                            font.bold: true
                            font.pixelSize: 11
                            opacity: 0.85
                            text: rowItem.modelData.category || ""
                        }
                    }

                    MouseArea {
                        id: catMouse

                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onClicked: {
                            const cat = rowItem.modelData.category;
                            const next = Object.assign({}, navRoot.collapsedCategories);
                            next[cat] = !Boolean(next[cat]);
                            navRoot.collapsedCategories = next;
                        }
                    }
                }

                Rectangle {
                    anchors.fill: parent
                    anchors.leftMargin: 6
                    color: rowItem.modelData.id === navRoot.currentMenuId ? palette.highlight : (itemMouse.containsMouse ? palette.midlight : "transparent")
                    radius: 4
                    visible: rowItem.modelData.rowType === "item"

                    RowLayout {
                        anchors.fill: parent
                        anchors.leftMargin: 8
                        anchors.rightMargin: 6
                        spacing: 4

                        Label {
                            Layout.fillWidth: true
                            color: rowItem.modelData.id === navRoot.currentMenuId ? palette.highlightedText : palette.text
                            elide: Text.ElideRight
                            font.bold: rowItem.modelData.id === navRoot.currentMenuId
                            font.pixelSize: 12
                            opacity: rowItem.modelData.planned ? 0.7 : 1.0
                            text: rowItem.modelData.title || ""
                        }

                        Rectangle {
                            border.color: palette.mid
                            border.width: 1
                            color: palette.window
                            implicitHeight: 18
                            implicitWidth: plannedLbl.implicitWidth + 8
                            radius: 3
                            visible: Boolean(rowItem.modelData.planned)

                            Label {
                                id: plannedLbl

                                anchors.centerIn: parent
                                font.pixelSize: 10
                                opacity: 0.8
                                text: "予定"
                            }
                        }
                    }

                    MouseArea {
                        id: itemMouse

                        anchors.fill: parent
                        cursorShape: Qt.PointingHandCursor
                        hoverEnabled: true
                        onClicked: {
                            const mid = rowItem.modelData.id;
                            const q = searchField.text.trim();
                            if (q.length > 0)
                                navRoot.searchLogged(q, navRoot._hitCount, mid);
                            navRoot.currentMenuId = mid;
                            navRoot.menuSelected(mid);
                        }
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                horizontalAlignment: Text.AlignHCenter
                opacity: 0.65
                text: "該当する機能が見つかりませんでした\n別のキーワードやタグをお試しください"
                visible: navRoot._visibleRows.length === 0
                width: parent.width - 16
                wrapMode: Text.WordWrap
            }
        }
    }
}
