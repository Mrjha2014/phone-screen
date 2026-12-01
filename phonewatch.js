// Tell phone-screen.sh whether the pointer is on the virtual phone output.
// Edges: PHONEWATCH_ON / PHONEWATCH_OFF
// Level, once a second: PHONEWATCH_STATE on|off

var last = null;

function pointerOnPhone(pos) {
    var screen = workspace.screenAt(pos);
    return !!(screen && screen.name && screen.name.indexOf("phone") !== -1);
}

function publish(onPhone) {
    if (onPhone === last) {
        return;
    }
    last = onPhone;
    print(onPhone ? "PHONEWATCH_ON" : "PHONEWATCH_OFF");
}

workspace.cursorPosChanged.connect(function (pos) {
    publish(pointerOnPhone(pos));
});

var timer = new QTimer();
timer.interval = 1000;
timer.timeout.connect(function () {
    var onPhone = pointerOnPhone(workspace.cursorPos);
    print(onPhone ? "PHONEWATCH_STATE on" : "PHONEWATCH_STATE off");
    publish(onPhone);
});
timer.start();
publish(pointerOnPhone(workspace.cursorPos));
