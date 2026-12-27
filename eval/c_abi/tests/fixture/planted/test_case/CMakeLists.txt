cmake_minimum_required(VERSION 3.10)
project(planted C)
add_library(planted SHARED planted.c call.c)
