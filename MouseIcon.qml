import QtQuick
import QtQuick.Shapes
import qs.Commons
import qs.Commons as Commons

Item {
  id: root

  property real iconSize: Style.font.icon
  property color color: Commons.Color.foreground

  implicitWidth: iconSize
  implicitHeight: iconSize
  width: iconSize
  height: iconSize

  Shape {
    width: 64
    height: 64
    transformOrigin: Item.TopLeft
    scale: root.width / 64
    antialiasing: true
    preferredRendererType: Shape.CurveRenderer

    ShapePath {
      fillColor: "transparent"
      strokeColor: root.color
      strokeWidth: 6.5
      capStyle: ShapePath.RoundCap
      joinStyle: ShapePath.RoundJoin

      PathSvg {
        path: "M 32 5 C 19 5 11 13 11 26 L 11 38 C 11 51 19 59 32 59 C 45 59 53 51 53 38 L 53 26 C 53 13 45 5 32 5 Z"
      }
    }

    ShapePath {
      fillColor: root.color
      strokeWidth: 0

      PathSvg {
        path: "M 29 17 A 3 3 0 0 1 35 17 L 35 27 A 3 3 0 0 1 29 27 Z"
      }
    }
  }
}
