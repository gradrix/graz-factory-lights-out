#!/bin/sh
# Calibration partial: the reference where eating does not grow the snake.
cp -r /solution/app/. /workspace/app/
sed -i 's/const body = eats ? s.snake : s.snake.slice(0, -1);/const body = s.snake.slice(0, -1);/' /workspace/app/logic.js
grep -q 'const body = s.snake.slice(0, -1);' /workspace/app/logic.js
