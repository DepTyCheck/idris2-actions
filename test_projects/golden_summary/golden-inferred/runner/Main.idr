module Main

import Test.Golden.RunnerHelper

main : IO ()
main = goldenRunner ["Fixture" `atDir` "cases"]
