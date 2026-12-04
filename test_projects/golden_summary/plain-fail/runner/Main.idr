module Main

import System

main : IO ()
main = do
  putStrLn "plain-fail executed"
  exitFailure
