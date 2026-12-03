const pi <- 3.141592653589793
const e <- 2.718281828459045
const tau <- 2 * pi
const inf <- float("inf")
const oo <- inf
const EPSILON <- 1e-18

class MathError(Exception):
end

class UndeFinedError(MathError):
end

/*
class Complex:
    def __init__(real, imag=none):
        if imag is none:
            result <- self._to_complex(real)
            self.real <- result.real
            self.imag <- result.imag
            self._update_polar()
            return
        end
        self.real <- real
        self.imag <- imag
        self._update_polar()
    end

    def _update_polar():
        self.r <- hypot(self.real, self.imag)
        self.theta <- atan2(self._imag, self._real)
    end

    def __add__(other):
        other <0 self._to_complex(other)
        return Complex(self.real + other.real, self.imag + other.imag)
    end
end
*/
def relative_error(self_val, real_val):
    /// 计算相对误差: |self - real| / |real|
    if abs(real_val) < EPSILON:
        return oo
    end
    return abs(self_val - real_val) / abs(real_val)
end