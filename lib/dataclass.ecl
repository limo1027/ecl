def dataclass(name, *args):
    class Inter:
        def __init__(*values):
            self.args <- args
            self.values <- values
            self.name <- name
        end
        def __str__():
            result <- "${self.name}("
            for i in 0..len(args):
                arg_name <- self.args[i][0]
                arg_type <- self.args[i][1]
                value <- self.values[i]
                result <- result + "${type(arg_type)} ${arg_name}=${value}"
                if i != len(args) - 1:
                    result <- result + ", "
                end
            end
            result <- result + ")"
            return result
        end
    end
    return Inter
end
print(dataclass("Person", ("name", str), ("age", int))("Alice", 18))