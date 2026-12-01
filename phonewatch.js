// Tell phone-screen.sh whether the pointer is on the virtual phone output.
// Edges: PHONEWATCH_ON / PHONEWATCH_OFF
// Level, once a second: PHONEWATCH_STATE on|off

var last = null;

function pointerOnPhone(pos) {
  try {
    if (!pos) {
      pos = workspace.cursorPos;
    }
    var x = pos.x;
    var y = pos.y;
    var outs = workspace.screens;
    for (var s = 0; s < outs.length; s++) {
      var name = outs[s].name || "";
      if (name.indexOf("phone") === -1) {
        continue;
      }
      var g = outs[s].geometry;
      if (x >= g.x && y >= g.y && x < g.x + g.width && y < g.y + g.height) {
        return true;
      }
    }
  } catch (err) {
    print("PHONEWATCH_ERR " + err);
  }
  return false;
}

function publish(onPhone) {
  if (onPhone === last) {
    return;
  }
  last = onPhone;
  print(onPhone ? "PHONEWATCH_ON" : "PHONEWATCH_OFF");
}

function beat() {
  try {
    var onPhone = pointerOnPhone(workspace.cursorPos);
    print(onPhone ? "PHONEWATCH_STATE on" : "PHONEWATCH_STATE off");
    publish(onPhone);
  } catch (err) {
    print("PHONEWATCH_ERR " + err);
  }
}

try {
  workspace.cursorPosChanged.connect(function () {
    try {
      publish(pointerOnPhone(workspace.cursorPos));
    } catch (err) {
      print("PHONEWATCH_ERR " + err);
    }
  });
} catch (err) {
  print("PHONEWATCH_ERR signal " + err);
}

var timer = new QTimer();
timer.interval = 1000;
timer.timeout.connect(beat);
timer.start();
beat();
