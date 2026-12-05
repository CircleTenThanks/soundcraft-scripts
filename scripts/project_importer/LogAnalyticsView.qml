pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Item {
    id: root

    required property var analyticsBridge

    ColumnLayout {
        anchors.fill: parent
        spacing: 10

        GroupBox {
            Layout.fillWidth: true
            title: "集計フィルタ・操作"

            Flow {
                anchors.fill: parent
                spacing: 10

                RowLayout {
                    spacing: 6

                    Label {
                        text: "集計期間:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 190
                        currentIndex: root.analyticsBridge.periodIndex
                        enabled: !root.analyticsBridge.busy
                        model: root.analyticsBridge.periodLabels
                        onActivated: function (idx) {
                            root.analyticsBridge.periodIndex = idx;
                        }
                    }
                }

                RowLayout {
                    spacing: 6

                    Label {
                        text: "画面絞込:"
                    }

                    ComboBox {
                        Layout.preferredWidth: 220
                        currentIndex: root.analyticsBridge.selectedTabIndex
                        enabled: !root.analyticsBridge.busy
                        model: root.analyticsBridge.tabFilterLabels
                        onActivated: function (idx) {
                            root.analyticsBridge.selectedTabIndex = idx;
                        }
                    }
                }

                Button {
                    enabled: !root.analyticsBridge.busy
                    text: root.analyticsBridge.busy ? "集計中..." : "再集計"
                    onClicked: root.analyticsBridge.refreshStats()
                }

                Button {
                    enabled: !root.analyticsBridge.busy && root.analyticsBridge.markdownReport.length > 0
                    highlighted: true
                    text: "Markdown レポートをコピー"
                    onClicked: root.analyticsBridge.copyMarkdownReport()
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 42
            border.color: "#d0d7de"
            border.width: 1
            color: "#f6f8fa"
            radius: 4

            Label {
                anchors.fill: parent
                anchors.margins: 10
                elide: Text.ElideRight
                font.bold: true
                text: root.analyticsBridge.summaryText
                verticalAlignment: Text.AlignVCenter
            }
        }

        TabBar {
            id: subTabBar

            Layout.fillWidth: true
            currentIndex: root.analyticsBridge.activeSubTab
            onCurrentIndexChanged: root.analyticsBridge.activeSubTab = currentIndex

            TabButton {
                text: "使用頻度ランキング"
            }

            TabButton {
                text: "検索ワード・タグ提案"
            }

            TabButton {
                text: "エラーログ・文脈"
            }

            TabButton {
                text: "Markdown レポート"
            }
        }

        StackLayout {
            Layout.fillHeight: true
            Layout.fillWidth: true
            currentIndex: subTabBar.currentIndex

            // 0: 使用頻度ランキング
            RowLayout {
                spacing: 10

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 1
                    title: "画面 (タブ) 別 操作回数"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.tabRankingItems
                        spacing: 4

                        delegate: Rectangle {
                            id: tabRow

                            required property var modelData

                            color: "#ffffff"
                            border.color: "#eaeef2"
                            border.width: 1
                            height: 32
                            radius: 3
                            width: ListView.view.width

                            Rectangle {
                                anchors.bottom: parent.bottom
                                anchors.left: parent.left
                                anchors.top: parent.top
                                color: "#ddf4ff"
                                radius: 3
                                width: Math.max(4, parent.width * Number(tabRow.modelData.ratio || 0))
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8

                                Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    text: tabRow.modelData.rank + ". " + tabRow.modelData.label
                                }

                                Label {
                                    font.bold: true
                                    text: tabRow.modelData.count + " 回"
                                }
                            }
                        }
                    }
                }

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 2
                    title: "機能・ボタン別 使用頻度ランキング (Top 60)"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.uiRankingItems
                        spacing: 4

                        delegate: Rectangle {
                            id: uiRow

                            required property var modelData

                            color: "#ffffff"
                            border.color: "#eaeef2"
                            border.width: 1
                            height: 30
                            radius: 3
                            width: ListView.view.width

                            Rectangle {
                                anchors.bottom: parent.bottom
                                anchors.left: parent.left
                                anchors.top: parent.top
                                color: "#dafbe1"
                                radius: 3
                                width: Math.max(4, parent.width * Number(uiRow.modelData.ratio || 0))
                            }

                            RowLayout {
                                anchors.fill: parent
                                anchors.leftMargin: 8
                                anchors.rightMargin: 8

                                Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    text: uiRow.modelData.rank + ". " + uiRow.modelData.label
                                }

                                Label {
                                    font.bold: true
                                    text: uiRow.modelData.count + " 回"
                                }
                            }
                        }
                    }
                }
            }

            // 1: 検索ワード・タグ提案
            RowLayout {
                spacing: 10

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 3
                    title: "未ヒット検索ワード & タグ追加候補提案"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.zeroHitItems
                        spacing: 6

                        delegate: Rectangle {
                            id: zeroRow

                            required property var modelData

                            border.color: "#e6c9a8"
                            border.width: 1
                            color: "#fff8f0"
                            height: 54
                            radius: 4
                            width: ListView.view.width

                            ColumnLayout {
                                anchors.fill: parent
                                anchors.margins: 6
                                spacing: 2

                                RowLayout {
                                    Layout.fillWidth: true

                                    Label {
                                        font.bold: true
                                        text: "「" + zeroRow.modelData.query + "」 (" + zeroRow.modelData.count + " 回)"
                                    }

                                    Item {
                                        Layout.fillWidth: true
                                    }

                                    Label {
                                        color: "#57606a"
                                        font.pixelSize: 11
                                        text: "直後遷移: " + zeroRow.modelData.inferred_next
                                    }
                                }

                                Label {
                                    Layout.fillWidth: true
                                    color: "#9a6700"
                                    elide: Text.ElideRight
                                    font.pixelSize: 11
                                    text: zeroRow.modelData.proposal
                                }
                            }
                        }
                    }
                }

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 2
                    title: "検索直後の遷移先傾向"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.transitionItems
                        spacing: 4

                        delegate: Rectangle {
                            id: transRow

                            required property var modelData

                            border.color: "#eaeef2"
                            border.width: 1
                            color: "#ffffff"
                            height: 36
                            radius: 3
                            width: ListView.view.width

                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 6

                                Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    text: "「" + transRow.modelData.query + "」 → " + transRow.modelData.menu
                                }

                                Label {
                                    font.bold: true
                                    text: transRow.modelData.count + " 回"
                                }
                            }
                        }
                    }
                }
            }

            // 2: エラーログ・直前操作コンテキスト
            RowLayout {
                spacing: 10

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 2
                    title: "エラー多発 直前操作コンテキスト (last_ui)"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.errorContextItems
                        spacing: 4

                        delegate: Rectangle {
                            id: ctxRow

                            required property var modelData

                            border.color: "#f5c2c7"
                            border.width: 1
                            color: "#fff5f5"
                            height: 36
                            radius: 3
                            width: ListView.view.width

                            RowLayout {
                                anchors.fill: parent
                                anchors.margins: 6

                                Label {
                                    Layout.fillWidth: true
                                    elide: Text.ElideRight
                                    text: ctxRow.modelData.context
                                }

                                Label {
                                    color: "#cf222e"
                                    font.bold: true
                                    text: ctxRow.modelData.count + " 件"
                                }
                            }
                        }
                    }
                }

                GroupBox {
                    Layout.fillHeight: true
                    Layout.fillWidth: true
                    Layout.preferredWidth: 3
                    title: "最新エラーログ抜粋 (最大 100 件)"

                    ListView {
                        anchors.fill: parent
                        clip: true
                        model: root.analyticsBridge.errorItems
                        spacing: 6

                        delegate: Rectangle {
                            id: errRow

                            required property var modelData

                            border.color: "#eaeef2"
                            border.width: 1
                            color: "#ffffff"
                            height: 58
                            radius: 4
                            width: ListView.view.width

                            ColumnLayout {
                                anchors.fill: parent
                                anchors.margins: 6
                                spacing: 2

                                Label {
                                    Layout.fillWidth: true
                                    color: "#57606a"
                                    elide: Text.ElideRight
                                    font.pixelSize: 11
                                    text: errRow.modelData.ts + " ｜ last_ui: " + errRow.modelData.last_ui
                                }

                                Label {
                                    Layout.fillWidth: true
                                    color: "#cf222e"
                                    elide: Text.ElideRight
                                    text: errRow.modelData.message
                                }
                            }
                        }
                    }
                }
            }

            // 3: Markdown レポートプレビュー
            GroupBox {
                Layout.fillHeight: true
                Layout.fillWidth: true
                title: "docs/tasks.md 運用見直し欄向け Markdown レポート"

                ScrollView {
                    anchors.fill: parent

                    TextArea {
                        font.family: "Menlo, Monaco, monospace"
                        font.pixelSize: 12
                        readOnly: true
                        text: root.analyticsBridge.markdownReport
                        wrapMode: TextEdit.Wrap
                    }
                }
            }
        }

        Label {
            Layout.fillWidth: true
            color: "#57606a"
            elide: Text.ElideRight
            text: root.analyticsBridge.statusText
        }
    }
}
